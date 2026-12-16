#!/usr/bin/env python3
# docrag - https://github.com/nozem79/docrag
# Copyright (C) 2026 Daniel Vos
# SPDX-License-Identifier: GPL-3.0-or-later
"""docrag - lokale, offline vraagbaak over Linux-documentatie (Debian, Ubuntu, Fedora, NixOS).

Gebruik:
  docrag app                      app-venster openen (start de server als die nog niet draait)
  docrag serve [--host H] [--port P]  alleen de webserver starten
  docrag fetch                    documentatie ophalen of bijwerken
  docrag index [--rebuild]        nieuwe en gewijzigde bestanden indexeren
  docrag update                   fetch + index
  docrag pull-index [--from HOST] index kopiëren van een andere machine (rsync over ssh)
  docrag ask [--system X] "vraag" vraag stellen (zonder vraag: interactief)
  docrag export-chats [-o BESTAND] [--markdown]   alle chats exporteren
  docrag import-chats BESTAND     chats importeren (bestaande worden samengevoegd)
  docrag stats                    overzicht van config, index en AI-servers
  docrag init                     eigen config aanmaken in ~/.config/docrag
  docrag add-source LINK [--name N] [--pick N]  documentatie zoeken en als bron toevoegen
  docrag publish                  index als kopie in de gedeelde map zetten (computer die indexeert)
  docrag sync                     nieuwste kopie uit de gedeelde map ophalen (andere computers)
"""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tarfile
import tomllib
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

from docrag_i18n import LANGUAGES, catalog, get_lang, set_lang, tr
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from fnmatch import fnmatch
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

VERSION = "1.8.0"
EXTS = {".md", ".markdown", ".html", ".htm", ".txt", ".rst", ".adoc"}
BATCH = 32
COLLECTION = "docs"
HISTORY_MESSAGES = 6     # aantal eerdere berichten dat het model meekrijgt
SERVER_RECHECK = 30      # seconden voordat opnieuw wordt gekeken welke server bereikbaar is
APP_IDLE_EXIT = 300      # app-server (browservenster) stopt als het venster zo lang niets van zich laat horen
HERE = Path(__file__).resolve().parent
CHAT_ID = re.compile(r"^[0-9a-f]{32}$")
USER_CONFIG = Path.home() / ".config/docrag/sources.toml"
SYSTEM_CONFIG = Path("/etc/docrag/sources.toml")

ALL_SYSTEMS = {"debian": "Debian", "ubuntu": "Ubuntu", "fedora": "Fedora", "nixos": "NixOS / Nix"}
SERVER_TYPES = {"ollama": "Ollama", "ollama-cloud": "Ollama Cloud", "openai": "OpenAI-compatibel"}   # labels via tr()

SYSTEM_PROMPT = (
    "Je bent een behulpzame Linux-assistent. "
    "Beantwoord de vraag alleen op basis van de bronnen die bij de vraag staan "
    "en wat eerder in dit gesprek is gezegd. "
    "Staat het antwoord er niet in, zeg dat dan eerlijk. "
    "Verwijs naar bronnen met hun nummer, zoals [1]. "
    "Geef commando's en configuratie in codeblokken. "
    "Antwoord in de taal van de vraag."
)

# Lengte van antwoorden (instelling general.answer_style). Standaard kort en bondig.
ANSWER_STYLES = {
    "kort": "Kort en bondig (standaard)",
    "normaal": "Normaal",
    "uitgebreid": "Uitgebreid met uitleg",
}
STYLE_PROMPTS = {
    "kort": (" Houd het antwoord kort en bondig: begin direct met de oplossing, zonder inleiding, "
             "herhaling van de vraag of samenvatting aan het eind. Geef alleen de stappen of commando's "
             "die nodig zijn, met hooguit één korte zin uitleg per stap. Gebruik meestal niet meer dan "
             "150 woorden, tenzij de vraag echt meer vraagt."),
    "normaal": " Geef een duidelijk antwoord zonder onnodige uitweidingen.",
    "uitgebreid": " Geef een volledig antwoord met uitleg over waarom elke stap nodig is.",
}


def answer_style(cfg):
    st = cfg["general"].get("answer_style", "kort")
    return st if st in ANSWER_STYLES else "kort"


def system_prompt(cfg, system_label=None):
    p = tr(SYSTEM_PROMPT) + tr(STYLE_PROMPTS[answer_style(cfg)])
    return p + (tr(" De vraag gaat over {system_label}.", system_label=system_label) if system_label else "")


class AIError(Exception):
    pass


OllamaError = AIError   # oude naam


# =====================================================================
# Configuratie
# =====================================================================

def expand(p):
    return Path(os.path.expanduser(str(p)))


def default_config_path():
    """Volgorde: $DOCRAG_CONFIG, ~/.config/docrag, /etc/docrag, map van het script."""
    env = os.environ.get("DOCRAG_CONFIG")
    candidates = [Path(env)] if env else []
    candidates += [USER_CONFIG, SYSTEM_CONFIG, Path.cwd() / "sources.toml", HERE / "sources.toml"]
    for p in candidates:
        if p.exists():
            return p
    sys.exit(tr("Geen sources.toml gevonden. Draai 'docrag init' of geef er een op met -c."))


def read_raw(path):
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return upgrade_raw(raw)


def upgrade_raw(raw):
    """Zet de oude notatie ([ollama] met servers) om naar de nieuwe."""
    old = raw.pop("ollama", None)
    if old is not None:
        servers = old.get("servers") or [{"name": "lokaal", "url": old.get("url", "http://localhost:11434"),
                                          "chat_model": old.get("chat_model", "qwen3:8b")}]
        raw.setdefault("servers", servers)
        emb = raw.setdefault("embedding", {})
        emb.setdefault("model", old.get("embed_model", "bge-m3"))
        if "think" in old:
            raw.setdefault("chat", {})["think"] = old["think"]
    for s in raw.get("servers", []):
        s.setdefault("type", "ollama")
    return raw


def normalize(raw):
    """Maakt van de ruwe TOML-gegevens een volledige config met standaardwaarden."""
    cfg = json.loads(json.dumps(raw))   # diepe kopie
    for key in ("general", "embedding", "chat", "index", "chats", "sync", "systems", "man"):
        cfg.setdefault(key, {})
    servers = cfg.setdefault("servers", [])
    for n, s in enumerate(servers):
        s.setdefault("name", f"server{n + 1}")
        s.setdefault("type", "ollama")
        s.setdefault("url", default_url(s["type"]))
        s["url"] = s["url"].rstrip("/")
        s.setdefault("chat_model", "")
        s.setdefault("auth", "token" if s["type"] in ("ollama-cloud", "openai") else "none")
        for k in ("api_key", "username", "password"):
            s.setdefault(k, "")
    e = cfg["embedding"]
    e.setdefault("model", "bge-m3")
    if not e.get("servers"):
        e["servers"] = [s["name"] for s in servers if s["type"] == "ollama"] or [s["name"] for s in servers]
    i = cfg["index"]
    i.setdefault("data_dir", "~/.local/share/docrag")
    i.setdefault("chunk_chars", 3000)
    i.setdefault("overlap_chars", 300)
    i.setdefault("top_k", 6)
    i["data_dir"] = expand(i["data_dir"])
    cfg["chats"]["dir"] = expand(cfg["chats"].get("dir", i["data_dir"] / "chats"))
    cfg.setdefault("git", [])
    cfg.setdefault("local", [])
    cfg.setdefault("web", [])
    cfg["man"].setdefault("enabled", False)
    cfg["general"].setdefault("setup_done", False)
    return cfg


def default_url(kind):
    return {"ollama": "http://localhost:11434", "ollama-cloud": "https://ollama.com",
            "openai": "https://api.openai.com/v1"}.get(kind, "http://localhost:11434")


def load_config(path):
    raw = read_raw(path)
    cfg = normalize(raw)
    cfg["_raw"], cfg["_path"] = raw, Path(path)
    apply_sync_role(cfg)
    set_lang(cfg["general"].get("language", ""))
    return cfg


# ---- rol van deze computer: index maken of index ophalen ----

def sync_role(cfg):
    role = cfg["sync"].get("role", "maker")
    return role if role in ("maker", "reader", "ssh") else "maker"


def share_dir(cfg):
    d = str(cfg["sync"].get("share_dir", "")).strip()
    return expand(d) if d else None


def apply_sync_role(cfg):
    """Bepaalt waar de index staat. Op een 'reader' is dat de laatst opgehaalde kopie,
    en komen de bronnen uit die kopie (met eigen aan/uit-keuzes)."""
    data = cfg["index"]["data_dir"]
    cfg["index"]["root"] = data
    if sync_role(cfg) != "reader":
        return
    try:
        current = (data / "snap" / "current").read_text().strip()
    except OSError:
        current = ""
    root = data / "snap" / current if current else None
    if not root or not (root / "meta.json").exists():
        cfg["index"]["root"] = data / "snap" / "leeg"
        cfg["git"], cfg["web"], cfg["local"] = [], [], []
        return
    cfg["index"]["root"] = root
    meta = json.loads((root / "meta.json").read_text())
    off = set(cfg["sync"].get("disabled_sources", []))
    src = meta.get("sources", {})
    cfg["git"] = [dict(s, enabled=s["name"] not in off and s.get("enabled", True) is not False) for s in src.get("git", [])]
    cfg["web"] = [dict(s, enabled=s["name"] not in off and s.get("enabled", True) is not False) for s in src.get("web", [])]
    cfg["local"] = [dict(s, path=str(root / "local" / s["name"]),
                         enabled=s["name"] not in off and s.get("enabled", True) is not False)
                    for s in src.get("local", [])]
    man = src.get("man") or {}
    cfg["man"] = {"enabled": bool(man.get("enabled")) and "man" not in off, "sections": man.get("sections", [])}
    cfg["embedding"]["model"] = meta.get("embed_model", cfg["embedding"]["model"])


# ---- TOML schrijven (alleen wat docrag nodig heeft) ----

def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{s}"'


def dump_toml(raw):
    order = ["general", "servers", "embedding", "chat", "index", "chats", "sync", "systems",
             "git", "web", "local", "man"]
    keys = order + [k for k in raw if k not in order]
    out = ["# docrag-configuratie (gemaakt door docrag; je mag hem met de hand aanpassen)", ""]
    for k in keys:
        v = raw.get(k)
        if v is None:
            continue
        if isinstance(v, list) and all(isinstance(x, dict) for x in v):
            for item in v:
                out.append(f"[[{k}]]")
                out += [f"{ik} = {_toml_value(iv)}" for ik, iv in item.items() if iv is not None]
                out.append("")
        elif isinstance(v, dict):
            if not v:
                continue
            out.append(f"[{k}]")
            out += [f'{ik if re.fullmatch(r"[A-Za-z0-9_-]+", ik) else _toml_value(ik)} = {_toml_value(iv)}'
                    for ik, iv in v.items() if iv is not None]
            out.append("")
    return "\n".join(out)


def save_raw(raw, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(dump_toml(raw), "utf-8")
    os.chmod(tmp, 0o600)          # kan API-sleutels bevatten
    tomllib.loads(tmp.read_text("utf-8"))   # controle: is het geldige TOML?
    os.replace(tmp, path)


def cmd_init():
    if USER_CONFIG.exists():
        print(tr("Bestaat al: {USER_CONFIG}", USER_CONFIG=USER_CONFIG))
        return
    src = next((p for p in (SYSTEM_CONFIG, HERE / "sources.toml") if p.exists()), None)
    if not src:
        sys.exit(tr("Geen standaardconfig gevonden om te kopiëren."))
    USER_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, USER_CONFIG)
    os.chmod(USER_CONFIG, 0o600)
    print(tr("Config aangemaakt: {USER_CONFIG}", USER_CONFIG=USER_CONFIG))
    print(tr("Pas die aan, of gebruik de instellingen in 'docrag app'."))


# ---- bronnen ----

def source_enabled(cfg, src):
    if src.get("enabled", True) is False:
        return False
    systems = src.get("systems")
    return not systems or any(s in cfg["systems"] for s in systems)


def configured_sources(cfg):
    """Alle bronnen uit de config, ook uitgezette: (soort, dict)."""
    out = [("git", s) for s in cfg["git"]] + [("web", s) for s in cfg["web"]] + [("local", s) for s in cfg["local"]]
    if cfg["man"].get("enabled") or "enabled" in cfg["man"]:
        out.append(("man", {"name": "man", "enabled": bool(cfg["man"].get("enabled")),
                            "systems": cfg["man"].get("systems", [])}))
    return out


def all_sources(cfg):
    out = [dict(s) for s in cfg["git"] + cfg["web"] + cfg["local"] if source_enabled(cfg, s)]
    if cfg["man"].get("enabled"):
        out.append({"name": "man", "systems": cfg["man"].get("systems", [])})
    return out


def sources_for_system(cfg, system):
    return [s["name"] for s in all_sources(cfg)
            if not s.get("systems") or system in s["systems"]]


# =====================================================================
# Ophalen
# =====================================================================

def _run_logged(cmd, log):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        for line in (r.stderr or r.stdout).strip().splitlines()[-5:]:
            log("    " + line)
        raise subprocess.CalledProcessError(r.returncode, cmd)


def fetch_git(src, base, log=print):
    dest = base / src["name"]
    paths = src.get("paths", [])
    if not (dest / ".git").exists():
        log(tr("  ophalen: {src_url}", src_url=src['url']))
        cmd = ["git", "clone", "--depth", "1", "--filter=blob:none"]
        if paths:
            cmd.append("--sparse")
        _run_logged(cmd + [src["url"], str(dest)], log)
        if paths:
            _run_logged(["git", "-C", str(dest), "sparse-checkout", "set", *paths], log)
    else:
        log(tr("  bijwerken: {src_name}", src_name=src['name']))
        _run_logged(["git", "-C", str(dest), "fetch", "--depth", "1", "origin"], log)
        _run_logged(["git", "-C", str(dest), "reset", "--hard", "FETCH_HEAD"], log)


def render_man(page, out):
    if out.exists() and out.stat().st_mtime >= page.stat().st_mtime:
        return
    env = dict(os.environ, MANWIDTH="100", MAN_KEEP_FORMATTING="", LC_ALL="C.UTF-8")
    try:
        man = subprocess.run(["man", "-l", "-Tutf8", str(page)], env=env,
                             capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        return
    txt = man.stdout.decode("utf-8", "replace")
    txt = re.sub(r"\x1b\[[0-9;]*m", "", txt)
    txt = re.sub(r".\x08", "", txt)
    if txt.strip():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(txt, "utf-8")


def man_roots():
    """Mappen met manpages. Gewone distro's: /usr/share/man. NixOS: systeem- en gebruikersprofiel."""
    user = os.environ.get("USER") or ""
    cands = ["/usr/share/man", "/usr/local/share/man", "/run/current-system/sw/share/man",
             f"/etc/profiles/per-user/{user}/share/man", str(Path.home() / ".nix-profile/share/man")]
    out = []
    for c in cands:
        p = Path(c)
        if p.is_dir() and p.resolve() not in [o.resolve() for o in out]:
            out.append(p)
    return out


def fetch_man(cfg, base, log=print):
    if not shutil.which("man"):
        log(tr("  man niet gevonden, manpages overgeslagen"))
        return
    jobs, seen = [], set()
    for sec in cfg["man"].get("sections", ["1", "5", "8"]):
        for root in man_roots():
            d = root / f"man{sec}"
            if not d.is_dir():
                continue
            for page in d.iterdir():
                name = re.sub(r"\.gz$", "", page.name)
                if (sec, name) in seen or not page.is_file():   # is_file volgt symlinks (NixOS)
                    continue
                seen.add((sec, name))
                jobs.append((page, base / f"man{sec}" / (name + ".txt")))
    log(tr("  manpages omzetten: {len_jobs} (alleen nieuwe of gewijzigde)", len_jobs=len(jobs)))
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as ex:
        list(ex.map(lambda j: render_man(*j), jobs))


def fetch_web(src, data_dir, log=print, progress=None, stop=None):
    import docrag_web
    log(tr("  website ophalen: {src_start}", src_start=src['start']))
    try:
        docrag_web.crawl_site(src, data_dir / "web" / src["name"], log=log, progress=progress, stop=stop)
    except docrag_web.WebError as e:
        log(tr("  FOUT bij {src_name}: {e}", src_name=src['name'], e=e))


def cmd_fetch(cfg, log=print, only=None, progress=None, stop=None):
    """Haalt documentatie op. only = naam van één bron."""
    base = cfg["index"]["data_dir"] / "src"
    base.mkdir(parents=True, exist_ok=True)
    log(tr("Documentatie ophalen...") if not only else tr("Bron {only} ophalen...", only=only))
    for src in cfg["git"]:
        if not source_enabled(cfg, src) or (only and src["name"] != only):
            continue
        try:
            fetch_git(src, base, log)
        except (subprocess.CalledProcessError, OSError) as e:
            log(tr("  FOUT bij {src_name}: {e}", src_name=src['name'], e=e))
    for src in cfg["web"]:
        if not source_enabled(cfg, src) or (only and src["name"] != only):
            continue
        if stop and stop.is_set():
            break
        fetch_web(src, cfg["index"]["data_dir"], log, progress, stop)
    if only:
        return
    if cfg["man"].get("enabled"):
        fetch_man(cfg, cfg["index"]["data_dir"] / "man", log)
    for src in cfg["local"]:
        if source_enabled(cfg, src) and not expand(src["path"]).exists():
            log(tr("  let op: {src_path} bestaat niet (pakket geïnstalleerd?)", src_path=src['path']))


# =====================================================================
# Bestanden lezen en opknippen
# =====================================================================

def source_roots(cfg):
    data = cfg["index"]["root"]
    roots = []
    for src in cfg["git"]:
        if source_enabled(cfg, src):
            root = data / "src" / src["name"]
            for p in src.get("paths") or [""]:
                roots.append((src["name"], root / p, root, src.get("exclude", [])))
    for src in cfg["web"]:
        if source_enabled(cfg, src):
            p = data / "web" / src["name"]
            roots.append((src["name"], p, p, []))
    for src in cfg["local"]:
        if source_enabled(cfg, src):
            p = expand(src["path"])
            roots.append((src["name"], p, p, src.get("exclude", [])))
    if cfg["man"].get("enabled"):
        roots.append(("man", data / "man", data / "man", []))
    return roots


def iter_sources(cfg):
    for name, root, rel_base, exclude in source_roots(cfg):
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in EXTS:
                continue
            rel = p.relative_to(rel_base)
            if any(rel.match(pat) or fnmatch(str(rel), pat) for pat in exclude):
                continue
            yield name, f"{name}/{rel}", p


def resolve_key(cfg, key):
    """Sleutel (bron/relatief/pad) naar een bestand op déze machine."""
    name, _, rel = key.partition("/")
    for src_name, _, base, _ in source_roots(cfg):
        if src_name != name or not rel:
            continue
        p = (base / rel).resolve()
        try:
            p.relative_to(base.resolve())
        except ValueError:
            return None
        if p.is_file():
            return p
    return None


class _HtmlToText(HTMLParser):
    SKIP = {"script", "style", "nav", "header", "footer"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("p", "div", "li", "tr", "br", "pre"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_md(path):
    """HTML naar Markdown met BeautifulSoup. Bewust geen pandoc: dat haalt soms bestanden
    van internet op (iframes) en kan dan blijven hangen."""
    try:
        import docrag_web
        return docrag_web.main_text(path.read_bytes())[1]
    except ImportError:
        pass
    except Exception:   # noqa: BLE001 - kapotte HTML: eenvoudige terugvaloptie
        pass
    p = _HtmlToText()
    p.feed(path.read_text("utf-8", "replace"))
    return "".join(p.out)


def adoc_to_md(text):
    out, in_code = [], False
    for line in text.splitlines():
        s = line.strip()
        if s in ("----", "...."):
            in_code = not in_code
            out.append("```")
            continue
        if not in_code:
            if re.match(r"^:[\w-]+:", s) or s.startswith(("//", "include::", "ifdef::", "endif::")):
                continue
            if re.match(r"^\[[^\]]*\]$", s):
                continue
            m = re.match(r"^(={1,6})\s+(.*)", line)
            if m:
                line = "#" * len(m.group(1)) + " " + m.group(2)
        out.append(line)
    return "\n".join(out)


def read_doc(path):
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm"):
        text = html_to_md(path)
    else:
        text = path.read_text("utf-8", "replace")
        if suffix == ".adoc":
            text = adoc_to_md(text)
        elif suffix in (".md", ".markdown"):
            text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
            text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
            text = re.sub(r"^\([\w.-]+\)=\s*$", "", text, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*(\{#[^}]*\})?\s*$")


def split_sections(text):
    sections, stack, buf, in_code = [], [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else HEADING.match(line)
        if m:
            if "".join(buf).strip():
                sections.append((" > ".join(stack), "\n".join(buf).strip()))
            level = len(m.group(1))
            stack = stack[:level - 1] + [m.group(2)]
            buf = [line]
        else:
            buf.append(line)
    if "".join(buf).strip():
        sections.append((" > ".join(stack), "\n".join(buf).strip()))
    return sections


def split_long(text, size, overlap):
    if len(text) <= size:
        return [text]
    parts, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        while len(para) > size:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(para[:size])
            para = para[size - overlap:]
        if len(cur) + len(para) + 2 > size and cur:
            parts.append(cur)
            cur = cur[-overlap:] + "\n\n" + para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur.strip():
        parts.append(cur)
    return parts


def chunk_doc(text, size, overlap):
    chunks, pending_head, pending = [], "", ""
    for head, body in split_sections(text):
        if pending and len(pending) + len(body) + 2 <= size:
            pending += "\n\n" + body
            pending_head = pending_head or head
            continue
        if pending:
            chunks.extend((pending_head, c) for c in split_long(pending, size, overlap))
        pending_head, pending = head, body
    if pending:
        chunks.extend((pending_head, c) for c in split_long(pending, size, overlap))
    return chunks


# =====================================================================
# AI-servers: Ollama, Ollama Cloud en OpenAI-compatibele API's
# =====================================================================

def _headers(server):
    h = {"Content-Type": "application/json", "User-Agent": f"docrag/{VERSION}"}
    auth = server.get("auth", "none")
    if auth == "token" and server.get("api_key"):
        h["Authorization"] = f"Bearer {server['api_key']}"
    elif auth == "basic" and server.get("username"):
        cred = f"{server['username']}:{server.get('password', '')}".encode()
        h["Authorization"] = "Basic " + base64.b64encode(cred).decode()
    return h


class ModelMissing(AIError):
    pass


def _http(server, method, path, body=None, timeout=600):
    req = urllib.request.Request(server["url"] + path, method=method, headers=_headers(server),
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        if e.code in (401, 403):
            if server.get("auth") == "token":
                raise AIError(tr("{server_name}: geen toegang ({e_code}). Klopt de API-sleutel? Die vul je in bij "
                                 "Instellingen, stap 1 (AI-servers), in het blok van deze server.",
                                 server_name=server['name'], e_code=e.code))
            raise AIError(tr("{server_name}: geen toegang ({e_code}). Klopt de API-sleutel of het wachtwoord?", server_name=server['name'], e_code=e.code))
        if e.code == 404 and "not found" in detail.lower() and body and body.get("model"):
            hint = (tr(" Download het via Instellingen > Zoekmodel, of met: ollama pull {body_model}", body_model=body['model'])
                    if server.get("type") == "ollama" else "")
            raise ModelMissing(tr("{server_name}: model '{body_model}' niet gevonden.{hint}", server_name=server['name'], body_model=body['model'], hint=hint))
        m = re.search(r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", detail)
        if m:
            raise AIError(tr("{server_name}: de vraag met documentatie is te lang voor het model ({n} woorddelen, "
                             "maximaal {max}). Kies minder bronnen per vraag, of een grotere contextgrootte "
                             "bij deze server in Instellingen.", server_name=server["name"], n=m.group(1), max=m.group(2)))
        raise AIError(tr("{server_name}: fout {e_code}: {detail}", server_name=server['name'], e_code=e.code, detail=detail))


def _is_openai(server):
    return server.get("type") == "openai"


def list_models(server, timeout=10):
    """Namen van beschikbare modellen."""
    try:
        if _is_openai(server):
            data = json.load(_http(server, "GET", "/models", timeout=timeout))
            return sorted(m.get("id", "") for m in data.get("data", []))
        data = json.load(_http(server, "GET", "/api/tags", timeout=timeout))
        return sorted(m.get("name", "") for m in data.get("models", []))
    except AIError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise AIError(tr("{server_name}: niet bereikbaar ({getattr_e_reason_e})", server_name=server['name'], getattr_e_reason_e=getattr(e, 'reason', e)))


def reachable(server):
    timeout = 4 if server["url"].startswith("https://") else 1.5
    try:
        path = "/models" if _is_openai(server) else ("/api/tags" if server.get("auth") != "none" else "/api/version")
        with _http(server, "GET", path, timeout=timeout):
            return True
    except (AIError, urllib.error.URLError, OSError):
        return False


def verify_access(server):
    """Extra controle bij diensten met een API-sleutel. De modellenlijst lukt soms ook zonder (geldige)
    sleutel; een minimale vraag van één woorddeel niet. Controleert meteen of het chatmodel bestaat."""
    if server["type"] not in ("ollama-cloud", "openai"):
        return None
    if not server.get("api_key"):
        raise AIError(tr("{name}: geen API-sleutel ingevuld.", name=server["name"]))
    model = server.get("chat_model")
    if not model or server["type"] != "ollama-cloud":
        return None          # OpenAI-compatibel: /models vraagt al om de sleutel
    try:
        _http(server, "POST", "/api/chat", {"model": model, "messages": [{"role": "user", "content": "hi"}],
                                           "stream": False, "options": {"num_predict": 1}}, timeout=60).read()
    except ModelMissing:
        raise AIError(tr("{name}: sleutel werkt, maar model '{model}' bestaat niet bij deze dienst.",
                         name=server["name"], model=model)) from None
    return True


def model_available(server, model):
    names = list_models(server)
    if _is_openai(server):
        return model in names
    want = model if ":" in model else model + ":latest"
    return any(n == model or n == want for n in names)


def provider_embed(server, model, texts, keep_alive=None):
    try:
        if _is_openai(server):
            data = json.load(_http(server, "POST", "/embeddings", {"model": model, "input": texts}))
            return [d["embedding"] for d in sorted(data["data"], key=lambda d: d.get("index", 0))]
        body = {"model": model, "input": texts}
        ka = keep_alive if keep_alive is not None else keep_alive_value(server)
        if ka is not None and server.get("type") == "ollama":
            body["keep_alive"] = ka
        data = json.load(_http(server, "POST", "/api/embed", body))
        return data["embeddings"]
    except (KeyError, ValueError) as e:
        raise AIError(tr("{server_name}: onverwacht antwoord bij embeddings ({e})", server_name=server['name'], e=e))


THINK_CHOICES = ("", "on", "off", "low", "medium", "high")


KEEP_CHOICES = ("", "0", "1m", "30m", "-1")


def keep_alive_value(server):
    """Hoe lang Ollama het model in het geheugen houdt (None = standaard van Ollama, 5 minuten)."""
    if server.get("type") != "ollama":
        return None
    v = str(server.get("keep_alive", ""))
    return {"": None, "0": 0, "-1": -1}.get(v, v) if v in KEEP_CHOICES else None


CTX_CHOICES = ("", "4096", "8192", "16384", "32768")
CTX_AUTO_MAX = 32768
ANSWER_RESERVE = 1024          # woorddelen die vrij blijven voor het antwoord
THINK_RESERVE = 2048           # extra ruimte als het model nadenkt


def est_tokens(messages):
    """Ruwe schatting van het aantal woorddelen (tokens): gemiddeld 3,5 tekens per woorddeel."""
    return int(sum(len(m["content"]) for m in messages) / 3.5) + 16 * len(messages)


def ctx_budget(server, think):
    """(contextgrootte die we Ollama vragen of None, maximum aantal woorddelen voor de vraag)."""
    reserve = ANSWER_RESERVE + (0 if think is False else THINK_RESERVE)
    if server.get("type") != "ollama":
        return None, 100000 - reserve          # cloud/OpenAI: ruime context, niets instellen
    fixed = str(server.get("num_ctx", ""))
    if fixed in CTX_CHOICES[1:]:
        return int(fixed), int(fixed) - reserve
    return "auto", CTX_AUTO_MAX - reserve


def auto_num_ctx(tokens, think):
    """Kleinste vaste stap die past, zodat Ollama het model niet bij elke vraag opnieuw laadt."""
    need = tokens + ANSWER_RESERVE + (0 if think is False else THINK_RESERVE)
    for size in (8192, 16384, CTX_AUTO_MAX):
        if need <= size:
            return size
    return CTX_AUTO_MAX


def think_value(server, default=None):
    """Instelling 'Denken' van een server naar de waarde voor Ollama (None = standaard van het model)."""
    choice = server.get("think", "")
    if choice == "on":
        return True
    if choice == "off":
        return False
    if choice in ("low", "medium", "high"):
        return choice
    return default


class ThinkSplitter:
    """Haalt de gedachtegang uit de antwoordtekst, ook als de server die niet apart aanlevert.

    Twee vormen komen voor:
    - <think> ... </think> gevolgd door het antwoord (oudere Ollama, OpenAI-compatibele servers);
    - alleen </think>: het chatsjabloon opent het denken zelf (bijv. qwen3:4b, de thinking-2507-versie,
      die altijd nadenkt, ook met denken uit). Dan weten we pas bij </think> dat alles ervoor
      gedachtegang was; dat melden we met ("rethink", tekst).
    """
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.buf = ""
        self.mode = "start"      # start -> (think) -> answer / done
        self.emitted = ""        # al als antwoord doorgegeven tekst (voor rethink)

    def _out(self, kind, text):
        if text:
            if kind == "content":
                self.emitted += text
            yield kind, text

    def feed(self, text):
        self.buf += text
        while True:
            if self.mode == "think":
                i = self.buf.find(self.CLOSE)
                if i < 0:
                    keep = len(self.CLOSE) - 1
                    yield from self._out("thinking", self.buf[:-keep] if len(self.buf) > keep else "")
                    self.buf = self.buf[-keep:] if len(self.buf) > keep else self.buf
                    return
                yield from self._out("thinking", self.buf[:i])
                self.buf = self.buf[i + len(self.CLOSE):].lstrip()
                self.mode = "done"
                continue
            if self.mode == "done":
                yield from self._out("content", self.buf)
                self.buf = ""
                return
            # start/answer: nog niet bekend of er gedachtegang in zit
            if self.mode == "start" and not (self.emitted + self.buf).strip():
                return
            if self.mode == "start":
                lead = (self.emitted + self.buf).lstrip()
                if lead.startswith(self.OPEN):
                    self.buf = lead[len(self.OPEN):]
                    self.mode = "think"
                    continue
                if len(lead) < len(self.OPEN) and self.OPEN.startswith(lead):
                    return       # misschien komt <think> nog
                self.mode = "answer"
            i = self.buf.find(self.CLOSE)
            if i >= 0:
                before = self.emitted + self.buf[:i]
                self.emitted = ""
                self.buf = self.buf[i + len(self.CLOSE):].lstrip()
                self.mode = "done"
                yield "rethink", before.strip()
                continue
            keep = len(self.CLOSE) - 1
            if len(self.buf) > keep:
                yield from self._out("content", self.buf[:-keep])
                self.buf = self.buf[-keep:]
            return

    def finish(self):
        if self.buf:
            yield ("thinking" if self.mode == "think" else "content"), self.buf
            self.buf = ""


def split_think(gen):
    sp = ThinkSplitter()
    for kind, text in gen:
        if kind == "content":
            yield from sp.feed(text)
        else:
            yield kind, text
    yield from sp.finish()


def provider_chat(server, messages, think=None):
    """Streamt een chatantwoord. Geeft een generator met (soort, tekst): soort is 'content' of 'thinking'."""
    model = server.get("chat_model")
    if not model:
        raise AIError(tr("{server_name}: geen chatmodel ingesteld.", server_name=server['name']))
    if _is_openai(server):
        resp = _http(server, "POST", "/chat/completions",
                     {"model": model, "messages": messages, "stream": True})

        def gen():
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                obj = json.loads(data)
                if obj.get("error"):
                    raise AIError(str(obj["error"]))
                for ch in obj.get("choices", []):
                    delta = ch.get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    if reasoning:
                        yield "thinking", reasoning
                    if delta.get("content"):
                        yield "content", delta["content"]
        return split_think(gen())

    think = think_value(server, think)
    # gpt-oss kent geen aan/uit, alleen niveaus
    if isinstance(think, bool) and model.startswith("gpt-oss"):
        think = "medium" if think else "low"
    payload = {"model": model, "messages": messages, "stream": True}
    num_ctx, _ = ctx_budget(server, think)
    if num_ctx == "auto":
        num_ctx = auto_num_ctx(est_tokens(messages), think)
    if num_ctx:
        payload["options"] = {"num_ctx": num_ctx}
    if think is not None:
        payload["think"] = think
    if keep_alive_value(server) is not None:
        payload["keep_alive"] = keep_alive_value(server)
    try:
        resp = _http(server, "POST", "/api/chat", payload)
    except AIError as e:
        if "think" in payload and "does not support thinking" in str(e):
            payload.pop("think")       # model kan niet denken: gewoon zonder instelling vragen
            resp = _http(server, "POST", "/api/chat", payload)
        else:
            raise

    def gen():
        for raw in resp:
            if not raw.strip():
                continue
            part = json.loads(raw)
            if part.get("error"):
                raise AIError(part["error"])
            msg = part.get("message", {})
            if msg.get("thinking"):
                yield "thinking", msg["thinking"]
            if msg.get("content"):
                yield "content", msg["content"]
    return split_think(gen())


def pull_model(server, model, progress):
    """Downloadt een model op een Ollama-server. progress(tekst, fractie of None)."""
    if server["type"] != "ollama":
        raise AIError(tr("Modellen downloaden kan alleen op een eigen Ollama-server."))
    resp = _http(server, "POST", "/api/pull", {"model": model, "stream": True}, timeout=3600)
    for raw in resp:
        if not raw.strip():
            continue
        part = json.loads(raw)
        if part.get("error"):
            raise AIError(part["error"])
        total, done = part.get("total"), part.get("completed")
        progress(part.get("status", ""), (done / total) if total and done else None)


class Router:
    """Kiest de eerste bereikbare server, onthoudt dat even, en valt terug bij storing."""

    def __init__(self):
        self.lock = threading.Lock()
        self.cache = {}

    def reset(self):
        with self.lock:
            self.cache.clear()

    def pick(self, kind, servers, refresh=False):
        with self.lock:
            hit = self.cache.get(kind)
            if hit and not refresh and time.time() - hit[1] < SERVER_RECHECK:
                return hit[0]
            # Alle servers tegelijk controleren (niet na elkaar), dan de eerste bereikbare kiezen.
            # Zo kost een uitgevallen server niet bij elke controle opnieuw een volle time-out per server.
            if servers:
                with ThreadPoolExecutor(max_workers=len(servers)) as ex:
                    ok = list(ex.map(reachable, servers))
                for s, up in zip(servers, ok):
                    if up:
                        self.cache[kind] = (s, time.time())
                        return s
            self.cache.pop(kind, None)
        names = ", ".join(f"{s['name']} ({s['url']})" for s in servers) or tr("geen servers ingesteld")
        raise AIError(tr("Geen AI-server bereikbaar: {names}", names=names))

    def call(self, kind, servers, fn):
        """Voert fn(server) uit; bij een verbindingsfout één keer opnieuw met een andere server."""
        for attempt in (0, 1):
            server = self.pick(kind, servers, refresh=attempt == 1)
            try:
                return fn(server), server
            except (urllib.error.URLError, OSError) as e:
                if attempt == 1:
                    raise AIError(tr("{server_name}: verbinding mislukt ({getattr_e_reason_e})", server_name=server['name'], getattr_e_reason_e=getattr(e, 'reason', e)))


ROUTER = Router()


def chat_servers(cfg):
    return [s for s in cfg["servers"] if s.get("chat_model")]


def embed_servers(cfg):
    by_name = {s["name"]: s for s in cfg["servers"]}
    return [by_name[n] for n in cfg["embedding"]["servers"] if n in by_name]


def embed(cfg, texts, keep_alive=None):
    model = cfg["embedding"]["model"]
    result, _ = ROUTER.call("embed", embed_servers(cfg), lambda s: provider_embed(s, model, texts, keep_alive))
    return result


# ---- videogeheugen ----

def _same_model(a, b):
    def norm(x):
        return x if ":" in x else x + ":latest"
    return bool(a and b) and norm(a) == norm(b)


def loaded_models(server):
    """Modellen die Ollama nu in het geheugen heeft (GET /api/ps)."""
    data = json.load(_http(server, "GET", "/api/ps", timeout=5))
    return [{"name": m.get("name") or m.get("model", ""), "size": m.get("size", 0),
             "size_vram": m.get("size_vram", 0), "expires_at": m.get("expires_at", "")}
            for m in data.get("models", [])]


def unload_model(server, model):
    """Geeft een model direct vrij (keep_alive 0). Zoekmodellen kennen geen 'generate': dan via embed."""
    try:
        _http(server, "POST", "/api/generate", {"model": model, "keep_alive": 0}, timeout=30).read()
    except AIError:
        _http(server, "POST", "/api/embed", {"model": model, "input": "", "keep_alive": 0}, timeout=30).read()


def docrag_models(cfg, server):
    names = [server.get("chat_model", "")]
    if server["name"] in cfg["embedding"]["servers"]:
        names.append(cfg["embedding"]["model"])
    return [n for n in names if n]


def memory_status(cfg):
    out = []
    for s in cfg["servers"]:
        if s["type"] != "ollama":
            continue
        item = {"server": s["name"], "url": s["url"], "models": [], "error": None}
        try:
            mine = docrag_models(cfg, s)
            for m in loaded_models(s):
                m["docrag"] = any(_same_model(m["name"], x) for x in mine)
                item["models"].append(m)
        except (AIError, urllib.error.URLError, OSError, ValueError) as e:
            item["error"] = str(getattr(e, "reason", e))
        out.append(item)
    return out


def free_memory(cfg, everything=False, log=print):
    """Geeft de modellen van docrag (of alle modellen) vrij op alle eigen Ollama-servers."""
    freed = []
    for item in memory_status(cfg):
        if item["error"]:
            continue
        server = next(s for s in cfg["servers"] if s["name"] == item["server"])
        for m in item["models"]:
            if everything or m["docrag"]:
                try:
                    unload_model(server, m["name"])
                    freed.append(tr("{m_name} op {server_name}", m_name=m['name'], server_name=server['name']))
                except (AIError, urllib.error.URLError, OSError) as e:
                    log(tr("Vrijgeven van {m_name} mislukt: {e}", m_name=m['name'], e=e))
    return freed


def release_embedding_model(cfg, log=print):
    """Na het indexeren: zoekmodel direct uit het videogeheugen halen."""
    for s in embed_servers(cfg):
        if s["type"] != "ollama":
            continue
        try:
            for m in loaded_models(s):
                if _same_model(m["name"], cfg["embedding"]["model"]):
                    unload_model(s, m["name"])
                    log(tr("Zoekmodel {m_name} vrijgegeven op {s_name}.", m_name=m['name'], s_name=s['name']))
        except (AIError, urllib.error.URLError, OSError, ValueError):
            pass


def active_chat_server(cfg):
    return ROUTER.pick("chat", chat_servers(cfg))


# =====================================================================
# Vectordatabase en indexeren
# =====================================================================

def get_collection(cfg, reset=False):
    try:
        import chromadb
    except ImportError:
        sys.exit(tr("chromadb ontbreekt. Installeer met: pip install chromadb (of: sudo docrag-setup)"))
    db = chromadb.PersistentClient(path=str(cfg["index"]["root"] / "chroma"))
    if reset and COLLECTION in [c if isinstance(c, str) else c.name for c in db.list_collections()]:
        db.delete_collection(COLLECTION)
    return db.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def manifest_path(cfg):
    return cfg["index"]["root"] / "manifest.json"


def meta_path(cfg):
    return cfg["index"]["root"] / "index_meta.json"


def index_embed_model(cfg):
    try:
        return json.loads(meta_path(cfg).read_text()).get("embed_model")
    except (OSError, ValueError):
        return None


EMBED_BATCH = 64     # stukken per embedding-verzoek
ADD_BATCH = 512      # stukken per schrijfactie naar de database


def cmd_index(cfg, rebuild=False, col=None, log=print, progress=None, stop=None, on_collection=None):
    """Indexeert nieuwe en gewijzigde bestanden. Geeft de (mogelijk nieuwe) collectie terug.

    Snelheid: stukken van verschillende bestanden worden samen naar het embeddingmodel gestuurd
    (EMBED_BATCH per verzoek) en in grote groepen weggeschreven (ADD_BATCH), terwijl het
    wegschrijven in een aparte thread gebeurt. Een bestand komt pas in het manifest als al zijn
    stukken echt in de database staan, zodat een onderbreking niets kapotmaakt.
    """
    model = cfg["embedding"]["model"]
    used = index_embed_model(cfg)
    if used and used != model and not rebuild:
        log(tr("Het zoekmodel is gewijzigd ({used} -> {model}): index wordt opnieuw opgebouwd.", used=used, model=model))
        rebuild = True
    if col is None or rebuild:
        col = get_collection(cfg, reset=rebuild)
        if on_collection:
            on_collection(col)    # webserver direct naar de nieuwe index laten wijzen
    mpath = manifest_path(cfg)
    manifest = {} if rebuild or not mpath.exists() else json.loads(mpath.read_text())

    current = {key: (name, path) for name, key, path in iter_sources(cfg)}
    # Uitgezette bronnen blijven in de index (ze worden bij zoeken overgeslagen);
    # alleen bestanden van actieve of verwijderde bronnen worden opgeruimd.
    known_names = {s["name"] for _, s in configured_sources(cfg)}
    active_names = {s["name"] for s in all_sources(cfg)}
    removed = [k for k in manifest if k not in current
               and (k.split("/", 1)[0] in active_names or k.split("/", 1)[0] not in known_names)]

    size, overlap = cfg["index"]["chunk_chars"], cfg["index"]["overlap_chars"]
    todo = []
    for key, (name, path) in current.items():
        data = path.read_bytes()
        h = hashlib.sha1(data).hexdigest()
        if manifest.get(key) != h:
            todo.append((key, name, path, h, len(data)))
    total_bytes = sum(t[4] for t in todo) or 1

    # Oude stukken van verwijderde en gewijzigde bestanden in één keer weghalen
    stale = removed + [t[0] for t in todo if t[0] in manifest]
    for i in range(0, len(stale), 200):
        col.delete(where={"key": {"$in": stale[i:i + 200]}})
    for k in removed:
        del manifest[k]
    for k in stale:
        manifest.pop(k, None)

    log(tr("Indexeren: {len_current} bestanden, {len_todo} nieuw of gewijzigd, {len_removed} verwijderd", len_current=len(current), len_todo=len(todo), len_removed=len(removed)))
    mpath.parent.mkdir(parents=True, exist_ok=True)
    meta_path(cfg).write_text(json.dumps({"embed_model": model}))
    if stale or removed:
        mpath.write_text(json.dumps(manifest))

    writer = ThreadPoolExecutor(max_workers=1)
    pending = None                      # (future, bestanden) van de lopende schrijfactie
    queue = []                          # stukken die nog een embedding nodig hebben: (id, tekst, meta)
    ready = []                          # stukken met embedding, klaar om weg te schrijven
    files = []                          # (sleutel, hash, laatste stuknummer) nog niet in de database
    embedded = 0                        # aantal stukken dat een embedding heeft
    total_chunks = 0
    done_bytes = 0
    started = time.time()

    def report(extra=""):
        if progress:
            # Voortgang naar hoeveelheid tekst, niet naar aantal bestanden: grote bestanden tellen zwaarder.
            frac = min(1.0, done_bytes / total_bytes)
            progress(frac, tr("{embedded} van {total_chunks}+ stukken{extra}", embedded=embedded, total_chunks=total_chunks, extra=extra))

    def wait_pending():
        nonlocal pending
        if pending:
            fut, done_files = pending
            fut.result()                # fouten bij het wegschrijven hier doorgeven
            for key, h in done_files:
                manifest[key] = h
            mpath.write_text(json.dumps(manifest))
            pending = None

    def embed_queue(all_of_it=False, label=""):
        nonlocal embedded
        while len(queue) >= EMBED_BATCH or (all_of_it and queue):
            part = queue[:EMBED_BATCH]
            del queue[:EMBED_BATCH]
            vecs = embed(cfg, [d for _, d, _ in part], keep_alive="10m")   # niet tussen porties vrijgeven
            ready.extend((i, d, m, v) for (i, d, m), v in zip(part, vecs))
            embedded += len(part)
            if label:
                report(label)
            write_ready()

    def write_ready(all_of_it=False):
        nonlocal pending
        if not ready or (len(ready) < ADD_BATCH and not all_of_it):
            return
        batch = ready[:]
        ready.clear()
        done = [(k, h) for k, h, end in files if end <= embedded]
        files[:] = [f for f in files if f[2] > embedded]
        wait_pending()
        pending = (writer.submit(col.add, ids=[b[0] for b in batch], documents=[b[1] for b in batch],
                                 metadatas=[b[2] for b in batch], embeddings=[b[3] for b in batch]), done)

    try:
        for n, (key, name, path, h, nbytes) in enumerate(todo, 1):
            if stop and stop.is_set():
                log(tr("Gestopt. Wat al klaar was, blijft bewaard."))
                break
            text = read_doc(path)
            chunks = chunk_doc(text, size, overlap) if text else []
            big = len(chunks) >= 200
            if big:
                log(tr("  groot bestand: {key} ({len_chunks} stukken, {nbytes_1024} KB)", key=key, len_chunks=len(chunks), nbytes_1024=nbytes // 1024))
            for i, (head, body) in enumerate(chunks):
                queue.append((hashlib.sha1(f"{key}#{i}".encode()).hexdigest(),
                              f"Bron: {key}\nOnderwerp: {head}\n\n{body}",
                              {"key": key, "source": name, "path": str(path), "heading": head}))
            total_chunks += len(chunks)
            files.append((key, h, total_chunks))
            embed_queue(label=tr(" (bezig met {key_rsplit_1_1})", key_rsplit_1_1=key.rsplit('/', 1)[-1]) if big else "")
            write_ready()
            done_bytes += nbytes
            report()
            if n % 100 == 0:
                rate = embedded / max(time.time() - started, 0.001)
                log(tr("  {n}/{len_todo} bestanden, {total_chunks} stukken ({rate:.0f} stukken/s)", n=n, len_todo=len(todo), total_chunks=total_chunks, rate=rate))
        embed_queue(all_of_it=True)
        if files and not ready:          # alleen lege bestanden over
            for k, h, _ in files:
                manifest[k] = h
            files.clear()
        write_ready(all_of_it=True)
        wait_pending()
        if todo:
            rate = embedded / max(time.time() - started, 0.001)
            log(tr("  {len_todo}/{len_todo} bestanden, {total_chunks} stukken ({rate:.0f} stukken/s)", len_todo=len(todo), total_chunks=total_chunks, rate=rate))
    finally:
        writer.shutdown(wait=True)
        if embedded:
            release_embedding_model(cfg, log)
    mpath.write_text(json.dumps(manifest))
    log(tr("Klaar. Index bevat {col_count} stukken.", col_count=col.count()))
    return col


# =====================================================================
# Index van een andere machine kopiëren
# =====================================================================

def server_running():
    if not shutil.which("pgrep"):
        return False
    r = subprocess.run(["pgrep", "-f", r"docrag(\.py)? .*(serve|app)"], capture_output=True, text=True)
    mine = str(os.getpid())
    return any(pid != mine for pid in r.stdout.split())


def cmd_pull_index(cfg, host, force):
    host = host or cfg["sync"].get("index_host")
    if not host:
        sys.exit(tr("Geef een machine op met --from, of vul index_host in bij de instellingen."))
    if not shutil.which("rsync"):
        sys.exit(tr("rsync ontbreekt. Installeer met: sudo apt install rsync (of dnf install rsync)"))
    if server_running() and not force:
        sys.exit(tr("docrag draait nog (app of webserver). Sluit die eerst "
                 "(systemctl --user stop docrag-web), of gebruik --force."))
    remote = cfg["sync"].get("index_path", ".local/share/docrag").rstrip("/") + "/"
    local = cfg["index"]["data_dir"]
    local.mkdir(parents=True, exist_ok=True)
    cmd = ["rsync", "-a", "--delete", "--info=progress2",
           "--exclude", "chats/", "--exclude", "chats.db*", "--exclude", "*.tmp", "--exclude", "browser/",
           f"{host}:{remote}", f"{local}/"]
    print(tr("Index ophalen:"), " ".join(cmd))
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        sys.exit(tr("rsync mislukt ({e_returncode}). Werkt 'ssh {host}' zonder wachtwoord?", e_returncode=e.returncode, host=host))
    print(tr("Klaar."))


# =====================================================================
# Zoeken en antwoorden
# =====================================================================

def retrieve(cfg, col, query, system=None, source=None):
    kw = {"query_embeddings": [embed(cfg, [query])[0]], "n_results": cfg["index"]["top_k"]}
    if source:
        kw["where"] = {"source": source}
    elif system:
        names = sources_for_system(cfg, system)
        if not names:
            return []
        kw["where"] = {"source": {"$in": names}}
    else:
        names = [s["name"] for s in all_sources(cfg)]
        if names:
            kw["where"] = {"source": {"$in": names}}
    res = col.query(**kw)
    dists = (res.get("distances") or [[None] * len(res["documents"][0])])[0]
    return [(d, dict(m, _dist=dist)) for d, m, dist in zip(res["documents"][0], res["metadatas"][0], dists)]


# =====================================================================
# Zoeken op internet (optioneel): eigen SearXNG of de zoekfunctie van Ollama
# =====================================================================

WEB_PROVIDERS = ("", "searxng", "ollama")
WEB_MODES = ("manual", "auto")
WEB_WEAK = 0.55          # cosine-afstand van de beste bron; groter = weinig passends in de eigen documentatie
WEB_PAGE_CHARS = 3000    # tekst per webpagina, net als een stuk documentatie


def web_settings(cfg):
    w = cfg.get("websearch") or {}
    return {"provider": w.get("provider", "") if w.get("provider") in WEB_PROVIDERS else "",
            "searxng_url": str(w.get("searxng_url", "")).rstrip("/"),
            "api_key": w.get("api_key", ""),
            "mode": w.get("mode") if w.get("mode") in WEB_MODES else "manual",
            "results": max(1, min(int(w.get("results", 3) or 3), 6))}


def ollama_search_server(cfg, w=None):
    """Server waarmee de zoekfunctie van Ollama wordt aangeroepen: eigen sleutel, of die van Ollama Cloud."""
    w = w or web_settings(cfg)
    if w.get("api_key"):
        return {"name": "Ollama web search", "type": "ollama-cloud", "url": "https://ollama.com",
                "auth": "token", "api_key": w["api_key"]}
    for s in cfg["servers"]:
        if s["type"] == "ollama-cloud" and s.get("api_key"):
            return s
    raise AIError(tr("Zoeken via Ollama: geen API-sleutel. Vul er een in bij 'Zoeken op internet', "
                     "of voeg Ollama Cloud met een sleutel toe in stap 1."))


def web_search(cfg, query, w=None):
    """Zoekresultaten als lijst van {title, url, content}."""
    import docrag_web
    w = w or web_settings(cfg)
    n = w["results"]
    if w["provider"] == "searxng":
        if not re.match(r"^https?://", w["searxng_url"]):
            raise AIError(tr("Vul het adres van je SearXNG in, bijvoorbeeld http://af4zoek:8080"))
        url = w["searxng_url"] + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
        req = urllib.request.Request(url, headers={"User-Agent": docrag_web.UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 403:
                raise AIError(tr("SearXNG weigert JSON (403). Zet in settings.yml onder 'search:' bij 'formats:' "
                                 "ook '- json' en herstart SearXNG.")) from None
            raise AIError(tr("SearXNG: fout {code}.", code=e.code)) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise AIError(tr("SearXNG niet bereikbaar ({e}).", e=getattr(e, "reason", e))) from None
        items = data.get("results", [])
    elif w["provider"] == "ollama":
        server = ollama_search_server(cfg, w)
        data = json.load(_http(server, "POST", "/api/web_search", {"query": query, "max_results": n}, timeout=30))
        items = data.get("results", [])
    else:
        return []
    out, seen = [], set()
    for it in items:
        u = str(it.get("url", ""))
        if not re.match(r"^https?://", u) or u in seen:
            continue
        seen.add(u)
        out.append({"title": str(it.get("title") or u)[:200], "url": u, "content": str(it.get("content") or "")})
        if len(out) >= n:
            break
    return out


def fetch_web_page(cfg, item, w):
    """Hoofdtekst van een gevonden pagina. Lukt dat niet, dan het stukje tekst van de zoekdienst."""
    import docrag_web
    text = ""
    try:
        if w["provider"] == "ollama":
            data = json.load(_http(ollama_search_server(cfg, w), "POST", "/api/web_fetch",
                                   {"url": item["url"]}, timeout=30))
            text = str(data.get("content") or "")
        else:
            req = urllib.request.Request(item["url"], headers={"User-Agent": docrag_web.UA,
                                                               "Accept": "text/html,text/plain;q=0.9"})
            with urllib.request.urlopen(req, timeout=12) as r:
                ctype = r.headers.get("Content-Type", "")
                raw = r.read(3_000_000)
            charset = re.search(r"charset=([\w-]+)", ctype)
            page = raw.decode(charset.group(1) if charset else "utf-8", errors="replace")
            if "html" in ctype:
                text = docrag_web.main_text(page, item["url"])[1]      # (titel, tekst)
            elif ctype.startswith("text/"):
                text = page
    except (AIError, urllib.error.URLError, OSError, ValueError, LookupError):
        text = ""
    text = re.sub(r"\n{3,}", "\n\n", text or "").strip()
    return (text or item["content"])[:WEB_PAGE_CHARS]


def web_hits(cfg, query, w=None):
    """Zoekt op internet en geeft bronnen in dezelfde vorm als retrieve()."""
    w = w or web_settings(cfg)
    results = web_search(cfg, query, w)
    if not results:
        return []
    with ThreadPoolExecutor(len(results)) as ex:
        texts = list(ex.map(lambda r: fetch_web_page(cfg, r, w), results))
    hits = []
    for r, text in zip(results, texts):
        doc = tr("Bron: {url} (internet)\nOnderwerp: {title}\n", url=r["url"], title=r["title"]) + text
        hits.append((doc, {"web": True, "url": r["url"], "key": r["url"], "heading": r["title"], "source": "internet"}))
    return hits


def web_query(question, history):
    """Zoekopdracht: de vraag; een korte vervolgvraag samen met de vorige vraag."""
    prev = [m["content"] for m in history if m["role"] == "user"][-1:]
    q = question if len(question) >= 40 or not prev else prev[0] + " " + question
    return re.sub(r"\s+", " ", q)[:300]


def needs_web(cfg, hits, asked):
    """asked: True (aangevinkt), False of None. Automatisch: als de eigen documentatie weinig oplevert."""
    w = web_settings(cfg)
    if not w["provider"]:
        return False
    if asked:
        return True
    if w["mode"] != "auto":
        return False
    best = hits[0][1].get("_dist") if hits else None
    return not hits or (best is not None and best > WEB_WEAK)


def merge_hits(local, web):
    """Internetbronnen na de 3 beste eigen bronnen, zodat ze bij inkorten niet als eerste verdwijnen."""
    return local[:3] + web + local[3:]


def build_messages(cfg, question, hits, history, system_label, budget):
    """Berichten voor het model. Past het niet, dan eerst de minst passende bronnen weg (tot 3; de beste
    staan vooraan), dan oudere gespreksberichten, dan meer bronnen, en als laatste redmiddel inkorten."""
    sys_msg = {"role": "system", "content": system_prompt(cfg, system_label)}
    hist = [{"role": m["role"], "content": m["content"]} for m in list(history)[-HISTORY_MESSAGES:]]
    docs = [d for d, _ in hits]
    web_note = tr("Bronnen met (internet) komen van websites en zijn minder betrouwbaar dan de handleidingen; "
                  "geef bij twijfel de handleidingen voorrang.\n\n") if any(m.get("web") for _, m in hits) else ""

    def make():
        context = "\n\n".join(f"[{i}] {d}" for i, d in enumerate(docs, 1))
        q = web_note + tr("Bronnen:\n\n{context}\n\nVraag: {question}", context=context, question=question)
        return [sys_msg] + hist + [{"role": "user", "content": q}]

    msgs = make()
    while est_tokens(msgs) > budget and len(docs) > 3:     # eerst de minst passende bronnen
        docs = docs[:-1]
        msgs = make()
    while est_tokens(msgs) > budget and hist:              # dan de oudste gespreksberichten
        hist = hist[2:] if len(hist) > 1 else []
        msgs = make()
    while est_tokens(msgs) > budget and len(docs) > 1:
        docs = docs[:-1]
        msgs = make()
    if est_tokens(msgs) > budget and docs:
        room = max(500, (budget - est_tokens(msgs[:-1])) * 3 - len(question) - 200)
        docs = [docs[0][:room]]
        msgs = make()
    return msgs


def start_answer(cfg, question, hits, history=(), system_label=None, indexing=False):
    think = cfg["chat"].get("think")
    servers, kind = chat_servers(cfg), "chat"
    if indexing and cfg["general"].get("avoid_busy_gpu"):
        # Zoekmodel draait op deze servers; liever een andere server voor de chat (scheelt videogeheugen).
        busy = {s["url"] for s in embed_servers(cfg)}
        others = [s for s in servers if s["url"] not in busy]
        if others:
            servers, kind = others + [s for s in servers if s["url"] in busy], "chat-indexing"
    def ask_server(s):
        _, budget = ctx_budget(s, think_value(s, think))
        return provider_chat(s, build_messages(cfg, question, hits, history, system_label, budget), think)

    gen, server = ROUTER.call(kind, servers, ask_server)
    return server, gen


def source_info(hits):
    out = []
    for i, (_, m) in enumerate(hits, 1):
        item = {"n": i, "key": m.get("key", ""), "heading": m.get("heading", ""), "source": m["source"]}
        if m.get("web"):
            item.update(web=True, url=m["url"])
        out.append(item)
    return out


def strip_think(text):
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.S)
    if "</think>" in text:           # alleen een sluittag: alles ervoor was gedachtegang
        text = text.rsplit("</think>", 1)[1]
    return text.strip()


def model_label(server):
    return tr("{server_chat_model} op {server_name}", server_chat_model=server['chat_model'], server_name=server['name'])


def cmd_ask(cfg, question, system, source, show_context, web=False):
    col = get_collection(cfg)
    if web and not web_settings(cfg)["provider"]:
        sys.exit(tr("Zoeken op internet staat uit. Kies een zoekdienst in de instellingen (stap Bronnen)."))
    if col.count() == 0 and not web:
        sys.exit(tr("De index is leeg. Draai eerst: docrag update (of pull-index)"))
    if system and system not in cfg["systems"]:
        sys.exit(tr("Onbekend systeem '{system}'. Kies uit: {join_cfg_systems}", system=system, join_cfg_systems=', '.join(cfg['systems'])))
    label = cfg["systems"].get(system) if system else None
    history = []

    def one(q):
        prev = [m["content"] for m in history if m["role"] == "user"][-1:]
        hits = retrieve(cfg, col, "\n".join(prev + [q]), system, source) if col.count() else []
        if needs_web(cfg, hits, web) and not source:
            print(tr("Zoeken op internet…"), flush=True)
            try:
                hits = merge_hits(hits, web_hits(cfg, (web_query(q, history) + " " + (label or "")).strip()))
            except AIError as e:
                print(tr("Zoeken op internet mislukt: {e}", e=e))
        if not hits:
            print(tr("Niets gevonden in de index."))
            return
        if show_context:
            print("\n\n".join(f"[{i}] {d}" for i, (d, _) in enumerate(hits, 1)) + "\n" + "-" * 60)
        server, gen = start_answer(cfg, q, hits, history, label)
        answer, thinking_shown = "", False
        for kind, t in gen:
            if kind == "rethink":
                answer = ""
                print(tr("\n\n(hierboven stond de gedachtegang van het model; het antwoord:)\n"), flush=True)
                continue
            if kind == "thinking":
                if not thinking_shown:
                    print(tr("(denkt na...)"), flush=True)
                    thinking_shown = True
                continue
            answer += t
            print(t, end="", flush=True)
        print(tr("\n\n({model_label_server})\nBronnen:", model_label_server=model_label(server)))
        for s in source_info(hits):
            head = f"  ({s['heading']})" if s["heading"] else ""
            where = s["url"] + tr(" (internet)") if s.get("web") else (resolve_key(cfg, s["key"]) or s["key"])
            print(f"  [{s['n']}] {where}{head}")
        history.extend([{"role": "user", "content": q}, {"role": "assistant", "content": strip_think(answer)}])

    if question:
        one(question)
        return
    print(tr("Stel je vraag (leeg of Ctrl+D om te stoppen). Vervolgvragen gebruiken het gesprek."))
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not q:
            break
        one(q)


def cmd_stats(cfg):
    print(f"docrag {VERSION}")
    print(f"Config: {cfg['_path']}")
    col = get_collection(cfg)
    mpath = manifest_path(cfg)
    manifest = json.loads(mpath.read_text()) if mpath.exists() else {}
    per = {}
    for k in manifest:
        s = k.split("/", 1)[0]
        per[s] = per.get(s, 0) + 1
    print(tr("Stukken in index: {col_count} (zoekmodel: {index_embed_model_cf})", col_count=col.count(), index_embed_model_cf=index_embed_model(cfg) or cfg['embedding']['model']))
    for s, n in sorted(per.items()):
        print(tr("  {s}: {n} bestanden", s=s, n=n))
    print(tr("Chats: {cfg_chats_dir} ({len_list_cfg_chats_d} bestanden)", cfg_chats_dir=cfg['chats']['dir'], len_list_cfg_chats_d=len(list(cfg['chats']['dir'].glob('*.json')))))
    print(tr("AI-servers (in volgorde van voorkeur):"))
    for s in cfg["servers"]:
        ok = "bereikbaar" if reachable(s) else tr("niet bereikbaar")
        print(tr("  {s_name} [{server_types_get_s_t}]: {s_url}  chatmodel {s_chat_model_or}  [{ok}]", s_name=s['name'], server_types_get_s_t=tr(SERVER_TYPES.get(s['type'], s['type'])), s_url=s['url'], s_chat_model_or=s['chat_model'] or '-', ok=ok))
    print(tr("Zoekmodel {cfg_embedding_model} via: {join_cfg_embedding_s}", cfg_embedding_model=cfg['embedding']['model'], join_cfg_embedding_s=', '.join(cfg['embedding']['servers'])))


# =====================================================================
# Bronnen beheren
# =====================================================================

KIND_LABEL = {"git": "git-repo", "web": "website", "local": "map", "man": "manpages"}


def sources_overview(cfg):
    try:
        manifest = json.loads(manifest_path(cfg).read_text())
    except (OSError, ValueError):
        manifest = {}
    counts = {}
    for k in manifest:
        n = k.split("/", 1)[0]
        counts[n] = counts.get(n, 0) + 1
    out = []
    for kind, s in configured_sources(cfg):
        where = {"git": s.get("url", ""), "web": s.get("start", ""), "local": str(s.get("path", "")),
                 "man": tr("manpages van deze computer")}[kind]
        if kind == "git" and s.get("paths"):
            where += "  (" + ", ".join(p + "/" for p in s["paths"]) + ")"
        out.append({"name": s["name"], "kind": kind, "kind_label": tr(KIND_LABEL[kind]), "where": where,
                    "enabled": s.get("enabled", True) is not False, "active": source_enabled(cfg, s),
                    "systems": s.get("systems", []), "own": bool(s.get("own")), "files": counts.get(s["name"], 0),
                    "max_pages": s.get("max_pages")})
    return out


def _clean_name(name, taken):
    base = re.sub(r"[^\w.-]+", "-", str(name).strip().lower()).strip("-.")[:40] or "bron"
    if base == "man":
        base = "man-extra"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def source_entry(body, taken):
    """Maakt een config-regel voor een nieuwe bron uit een gekozen kandidaat of map."""
    systems = [s for s in body.get("systems", []) if s in ALL_SYSTEMS]
    kind = body.get("kind") or (body.get("candidate") or {}).get("kind")
    name = _clean_name(body.get("name") or "bron", taken)
    if kind == "local":
        path = str(body.get("path", "")).strip()
        if not path or not expand(path).is_dir():
            raise ValueError(tr("Map bestaat niet: {path}", path=path))
        return "local", {"name": name, "path": path, "systems": systems, "own": True}
    c = body.get("candidate") or {}
    if kind == "git":
        url = str(c.get("url") or body.get("url") or "").strip()
        if not re.match(r"^(https?|git|ssh)://|^git@", url):
            raise ValueError(tr("Ongeldige git-link."))
        e = {"name": name, "url": url, "paths": [str(x) for x in c.get("paths", []) if x],
             "systems": systems, "own": True}
        return "git", e
    if kind == "web":
        start = str(c.get("start") or "").strip()
        if not re.match(r"^https?://", start):
            raise ValueError(tr("Ongeldige link."))
        e = {"name": name, "start": start, "prefixes": [str(x) for x in c.get("prefixes", []) if x] or None,
             "method": c.get("method") if c.get("method") in ("llms", "sitemap", "crawl") else "crawl",
             "max_pages": max(10, min(int(body.get("max_pages") or 2000), 50000)),
             "systems": systems, "own": True}
        if c.get("llms_url"):
            e["llms_url"] = str(c["llms_url"])
        if c.get("sitemaps"):
            e["sitemaps"] = [str(x) for x in c["sitemaps"]]
        return "web", {k: v for k, v in e.items() if v is not None}
    raise ValueError(tr("Onbekende soort bron."))


def raw_add_source(raw, kind, entry):
    raw.setdefault(kind, []).append(entry)


def raw_set_enabled(raw, name, enabled):
    if name == "man":
        raw.setdefault("man", {})["enabled"] = bool(enabled)
        return True
    for kind in ("git", "web", "local"):
        for s in raw.get(kind, []):
            if s.get("name") == name:
                if enabled:
                    s.pop("enabled", None)
                else:
                    s["enabled"] = False
                return True
    return False


def raw_remove_source(raw, name):
    for kind in ("git", "web", "local"):
        for s in list(raw.get(kind, [])):
            if s.get("name") == name:
                if not s.get("own"):
                    raise ValueError(tr("Standaardbronnen kun je alleen uitzetten, niet verwijderen."))
                raw[kind].remove(s)
                return kind
    raise ValueError(tr("Bron {name} niet gevonden.", name=name))


def purge_source_data(cfg, name, col):
    """Verwijdert opgehaalde bestanden en indexstukken van een verwijderde bron."""
    data = cfg["index"]["root"]
    for d in (data / "web" / name, data / "src" / name):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    col.delete(where={"source": name})
    mpath = manifest_path(cfg)
    try:
        manifest = json.loads(mpath.read_text())
        mpath.write_text(json.dumps({k: v for k, v in manifest.items() if k.split("/", 1)[0] != name}))
    except (OSError, ValueError):
        pass


def cmd_add_source(cfg, url, name, pick, systems, max_pages, yes):
    import docrag_web
    print(tr("Documentatie zoeken vanaf {url} ...", url=url))
    try:
        cands = docrag_web.discover(url, log=lambda s: print("  " + s))
    except docrag_web.WebError as e:
        sys.exit(str(e))
    if not cands:
        sys.exit(tr("Geen documentatie gevonden. Probeer de link van de documentatiesite of de git-repo zelf."))
    print(tr("\nGevonden:"))
    for i, c in enumerate(cands, 1):
        how = {"llms": "llms.txt", "sitemap": "sitemap", "crawl": tr("links volgen")}.get(c.get("method"), "git")
        size = c["pages"] or c.get("links_on_start") or "?"
        label = c["title"] if c["kind"] == "git" else f"{c['prefixes'][0]}  ({c.get('title', '')[:50]})"
        print(f"  {i}. [{'git-repo' if c['kind'] == 'git' else 'website'}] {label}")
        print(tr("     ongeveer {size} pagina's/bestanden, via {how}", size=size, how=how) + ("   <- aanbevolen" if c.get("recommended") else ""))
        for w in c.get("warnings", []):
            print(tr("     let op: {w}", w=w))
    if pick is None:
        if yes:
            pick = 1
        else:
            try:
                pick = int(input(tr("\nWelke toevoegen? [1-{len_cands}, 0 = geen] ", len_cands=len(cands))).strip() or "1")
            except (ValueError, EOFError):
                pick = 0
    if not 1 <= pick <= len(cands):
        print(tr("Niets toegevoegd."))
        return
    c = cands[pick - 1]
    raw = json.loads(json.dumps(cfg["_raw"]))
    taken = {s["name"] for _, s in configured_sources(cfg)}
    kind, entry = source_entry({"candidate": c, "name": name or docrag_web.suggest_name(c),
                                "systems": systems, "max_pages": max_pages}, taken)
    raw_add_source(raw, kind, entry)
    path = USER_CONFIG if cfg["_path"] == SYSTEM_CONFIG or not os.access(cfg["_path"].parent, os.W_OK) else cfg["_path"]
    save_raw(raw, path)
    print(tr("Bron '{entry_name}' toegevoegd aan {path}. Ophalen en indexeren...", entry_name=entry['name'], path=path))
    cfg = load_config(path)
    cmd_fetch(cfg, only=entry["name"])
    cmd_index(cfg)
    maybe_publish(cfg)


# =====================================================================
# Index delen via een map (Nextcloud, Syncthing, NAS)
# =====================================================================

SNAP_FILE = "docrag-index.tar.gz"
SNAP_META = "docrag-index.json"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def snapshot_sources(cfg):
    """Bronnenlijst zoals die in de kopie komt (zonder lokale details als exclude-paden)."""
    keep = ("name", "url", "paths", "exclude", "start", "prefixes", "method", "max_pages",
            "llms_url", "sitemaps", "systems", "enabled", "own")
    return {"git": [{k: s[k] for k in keep if k in s} for s in cfg["git"]],
            "web": [{k: s[k] for k in keep if k in s} for s in cfg["web"]],
            "local": [{k: s[k] for k in ("name", "systems", "enabled", "own") if k in s} for s in cfg["local"]],
            "man": {"enabled": bool(cfg["man"].get("enabled")), "sections": cfg["man"].get("sections", [])}}


def publish_snapshot(cfg, log=print):
    """Zet de index als één bestand in de gedeelde map. Alleen op de computer die indexeert."""
    target = share_dir(cfg)
    if not target:
        raise ValueError(tr("Geen gedeelde map ingesteld."))
    if sync_role(cfg) == "reader":
        raise ValueError(tr("Deze computer haalt de index op; hij deelt hem niet."))
    target.mkdir(parents=True, exist_ok=True)
    root = cfg["index"]["root"]
    if not (root / "chroma").exists():
        raise ValueError(tr("Er is nog geen index om te delen."))
    created = datetime.now().astimezone().isoformat(timespec="seconds")
    meta = {"format": "docrag-index", "version": 1, "docrag": VERSION, "created": created,
            "machine": socket.gethostname(), "embed_model": index_embed_model(cfg) or cfg["embedding"]["model"],
            "sources": snapshot_sources(cfg)}
    tmp = target / f".{SNAP_FILE}.{os.getpid()}.tmp"
    log(tr("Index-kopie maken in {target} ...", target=target))
    count = 0
    with tarfile.open(tmp, "w:gz", compresslevel=6) as tar:
        info = tarfile.TarInfo("meta.json")
        data = json.dumps(meta, ensure_ascii=False, indent=1).encode()
        info.size, info.mtime = len(data), time.time()
        tar.addfile(info, BytesIO(data))
        for name in ("manifest.json", "index_meta.json"):
            if (root / name).exists():
                tar.add(root / name, arcname=name)
        tar.add(root / "chroma", arcname="chroma")
        # Leesbare documentatie, zodat bronnen op de andere computer te openen zijn
        for src_name, folder, base, exclude in source_roots(cfg):
            if not folder.exists():
                continue
            kind = "man" if src_name == "man" else next((k for k, s in configured_sources(cfg) if s["name"] == src_name), "local")
            for f in folder.rglob("*"):
                if not f.is_file() or f.suffix.lower() not in EXTS or ".git" in f.parts:
                    continue
                rel = f.relative_to(base)
                arc = {"git": f"src/{src_name}/{rel}", "web": f"web/{src_name}/{rel}", "man": f"man/{rel}",
                       "local": f"local/{src_name}/{rel}"}[kind]
                tar.add(f, arcname=arc)
                count += 1
    meta["sha256"], meta["size"] = _sha256(tmp), tmp.stat().st_size
    os.replace(tmp, target / SNAP_FILE)
    mtmp = target / f".{SNAP_META}.{os.getpid()}.tmp"
    mtmp.write_text(json.dumps({k: v for k, v in meta.items() if k != "sources"}, indent=1))
    os.replace(mtmp, target / SNAP_META)
    log(tr("Gedeeld: {count} documenten, {meta_size_1024_1024} MB ({target_snap_file})", count=count, meta_size_1024_1024=meta['size'] // (1024 * 1024), target_snap_file=target / SNAP_FILE))
    return meta


def snapshot_status(cfg):
    """Wat staat er in de gedeelde map, en wat heeft deze computer?"""
    out = {"role": sync_role(cfg), "share_dir": str(share_dir(cfg) or ""), "remote": None, "local": None}
    d = share_dir(cfg)
    if d and (d / SNAP_META).exists():
        try:
            out["remote"] = json.loads((d / SNAP_META).read_text())
        except (OSError, ValueError):
            pass
    root = cfg["index"]["root"]
    if sync_role(cfg) == "reader" and (root / "meta.json").exists():
        m = json.loads((root / "meta.json").read_text())
        out["local"] = {k: m.get(k) for k in ("created", "machine", "docrag")} | {"id": root.name}
    return out


def import_snapshot(cfg, log=print, force=False):
    """Haalt een nieuwere kopie uit de gedeelde map. Geeft het pad van de nieuwe index, of None."""
    d = share_dir(cfg)
    if not d:
        raise ValueError(tr("Geen gedeelde map ingesteld."))
    try:
        remote = json.loads((d / SNAP_META).read_text())
    except (OSError, ValueError):
        log(tr("Nog geen index-kopie gevonden in {d}.", d=d))
        return None
    data = cfg["index"]["data_dir"]
    snaps = data / "snap"
    snaps.mkdir(parents=True, exist_ok=True)
    try:
        current = (snaps / "current").read_text().strip()
    except OSError:
        current = ""
    new_id = remote["sha256"][:16]
    if new_id == current and not force:
        log(tr("Index is al bijgewerkt (kopie van {remote_get_machine}, {remote_get_created}).", remote_get_machine=remote.get('machine', '?'), remote_get_created=remote.get('created', '?')))
        return None
    tar_path = d / SNAP_FILE
    if not tar_path.exists() or tar_path.stat().st_size != remote.get("size") or _sha256(tar_path) != remote["sha256"]:
        log(tr("De kopie in de map is nog niet volledig gesynchroniseerd. Later opnieuw proberen."))
        return None
    log(tr("Nieuwe index-kopie van {remote_get_machine} ({remote_get_created}) uitpakken...", remote_get_machine=remote.get('machine', '?'), remote_get_created=remote.get('created', '?')))
    target = snaps / new_id
    tmp = snaps / f".{new_id}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with tarfile.open(tar_path, "r:gz") as tar:
        try:
            tar.extractall(tmp, filter="data")
        except TypeError:   # oudere Python zonder filter
            for m in tar.getmembers():
                if m.name.startswith(("/", "..")) or ".." in Path(m.name).parts:
                    raise ValueError(tr("Onveilig pad in kopie: {m_name}", m_name=m.name))
            tar.extractall(tmp)
    shutil.rmtree(target, ignore_errors=True)
    os.replace(tmp, target)
    ctmp = snaps / ".current.tmp"
    ctmp.write_text(new_id)
    os.replace(ctmp, snaps / "current")
    log(tr("Klaar. De nieuwe index wordt gebruikt."))
    return target


def cleanup_snapshots(cfg):
    """Verwijdert oude, niet meer gebruikte kopieën (bij het starten)."""
    snaps = cfg["index"]["data_dir"] / "snap"
    try:
        current = (snaps / "current").read_text().strip()
    except OSError:
        return
    for p in snaps.iterdir():
        if p.is_dir() and p.name != current:
            shutil.rmtree(p, ignore_errors=True)


def maybe_publish(cfg, log=print):
    if sync_role(cfg) == "maker" and share_dir(cfg):
        try:
            publish_snapshot(cfg, log)
        except (ValueError, OSError) as e:
            log(tr("Delen mislukt: {e}", e=e))


# =====================================================================
# Chatgeschiedenis: één JSON-bestand per chat
# =====================================================================

class ChatStore:
    def __init__(self, folder, legacy_db=None):
        self.lock = threading.Lock()
        self.set_dir(folder)
        if legacy_db and legacy_db.exists():
            self._import_sqlite(legacy_db)

    def set_dir(self, folder):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cache = {}     # bestandsnaam -> (mtime_ns, grootte, inhoud); alleen voor _scan

    def _path(self, chat_id):
        return self.dir / f"{chat_id}.json"

    def _write(self, chat):
        tmp = self.dir / f".{chat['id']}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(chat, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, self._path(chat["id"]))

    @staticmethod
    def _read(path):
        try:
            data = json.loads(path.read_text("utf-8"))
            return data if isinstance(data, dict) and CHAT_ID.match(str(data.get("id", ""))) else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _merge(chats):
        newest = max(chats, key=lambda c: c.get("updated", 0))
        msgs, deleted = {}, set()
        for c in chats:
            deleted.update(c.get("deleted", []))
            for m in c.get("messages", []):
                msgs.setdefault(m["id"], m)
        merged = dict(newest)
        # berichten die op een andere computer zijn vervangen (vraag aangepast), niet terughalen
        merged["messages"] = sorted((m for i, m in msgs.items() if i not in deleted),
                                    key=lambda m: (m.get("created", 0), m["id"]))
        if deleted:
            merged["deleted"] = sorted(deleted)
        merged["updated"] = max(c.get("updated", 0) for c in chats)
        # vastpinnen: de laatste wijziging daarvan wint, los van nieuwe berichten
        pin = max(chats, key=lambda c: c.get("pin_changed", 0))
        merged["pinned"] = bool(pin.get("pinned"))
        merged["pin_changed"] = pin.get("pin_changed", 0)
        return merged

    def _read_cached(self, p):
        """Leest een chatbestand alleen opnieuw als het veranderd is (ook door Nextcloud/Syncthing)."""
        try:
            st = p.stat()
        except OSError:
            return None
        hit = self._cache.get(p.name)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2]
        data = self._read(p)
        self._cache[p.name] = (st.st_mtime_ns, st.st_size, data)
        return data

    def _scan(self):
        groups = {}
        names = set()
        for p in self.dir.glob("*.json"):
            names.add(p.name)
            data = self._read_cached(p)
            if data:
                groups.setdefault(data["id"], []).append((p, data))
        for gone in set(self._cache) - names:
            del self._cache[gone]
        chats = {}
        for cid, items in groups.items():
            if len(items) == 1 and items[0][0].name == f"{cid}.json":
                chats[cid] = items[0][1]
                continue
            merged = self._merge([d for _, d in items])
            self._write(merged)
            for p, _ in items:
                if p.name != f"{cid}.json":
                    p.unlink(missing_ok=True)
            chats[cid] = merged
        return chats

    def _load(self, chat_id):
        if not CHAT_ID.match(chat_id):
            return None
        conflicts = [p for p in self.dir.glob(f"{chat_id}*.json") if p.name != f"{chat_id}.json"]
        if conflicts:
            chat = self._scan().get(chat_id)
            return json.loads(json.dumps(chat)) if chat else None   # kopie: cache niet aanpassen
        return self._read(self._path(chat_id))

    def list(self):
        with self.lock:
            chats = self._scan().values()
        return sorted(({"id": c["id"], "title": c.get("title", ""), "system": c.get("system"),
                        "updated": c.get("updated", 0), "pinned": bool(c.get("pinned"))} for c in chats),
                      key=lambda c: c["updated"], reverse=True)

    def create(self, system=None, title=None):
        now = time.time()
        chat = {"id": uuid.uuid4().hex, "title": title or tr("Nieuwe chat"), "system": system,
                "created": now, "updated": now, "messages": []}
        with self.lock:
            self._write(chat)
        return chat["id"]

    def get(self, chat_id):
        with self.lock:
            return self._load(chat_id)

    def update(self, chat_id, **fields):
        with self.lock:
            chat = self._load(chat_id)
            if not chat:
                return
            for k in ("title", "system"):
                if k in fields:
                    chat[k] = fields[k]
            if "pinned" in fields:
                chat["pinned"] = bool(fields["pinned"])
                chat["pin_changed"] = time.time()
            if "title" in fields or "system" in fields:   # vastpinnen verandert de volgorde niet
                chat["updated"] = time.time()
            self._write(chat)

    def delete(self, chat_id):
        if not CHAT_ID.match(chat_id):
            return
        with self.lock:
            for p in self.dir.glob(f"{chat_id}*.json"):
                p.unlink(missing_ok=True)

    def add_message(self, chat_id, role, content, sources=None, model=None, **fields):
        with self.lock:
            chat = self._load(chat_id)
            if not chat:
                return
            for k in ("title", "system"):
                if k in fields:
                    chat[k] = fields[k]
            now = time.time()
            msg = {"id": uuid.uuid4().hex, "role": role, "content": content, "created": now}
            if sources:
                msg["sources"] = sources
            if model:
                msg["model"] = model
            if fields.get("thinking"):
                msg["thinking"] = fields["thinking"]
            if fields.get("error"):
                msg["error"] = True
            chat["messages"].append(msg)
            chat["updated"] = now
            self._write(chat)
            return msg["id"]

    def truncate(self, chat_id, from_id):
        """Haalt een bericht en alles erna weg (vraag aanpassen of opnieuw laten beantwoorden).
        Geeft False als het bericht niet bestaat."""
        with self.lock:
            chat = self._load(chat_id)
            ids = [m["id"] for m in chat["messages"]] if chat else []
            if from_id not in ids:
                return False
            cut = ids.index(from_id)
            gone = ids[cut:]
            chat["messages"] = chat["messages"][:cut]
            chat["deleted"] = sorted(set(chat.get("deleted", [])) | set(gone))[-500:]
            chat["updated"] = time.time()
            self._write(chat)
            return True

    def export_all(self):
        with self.lock:
            chats = list(self._scan().values())
        chats.sort(key=lambda c: c.get("updated", 0), reverse=True)
        return {"format": "docrag-chats", "version": 1,
                "exported": datetime.now().astimezone().isoformat(timespec="seconds"),
                "count": len(chats), "chats": chats}

    @staticmethod
    def _clean(chat):
        if not isinstance(chat, dict) or not isinstance(chat.get("messages", []), list):
            return None
        cid = str(chat.get("id", ""))
        if not CHAT_ID.match(cid):
            cid = uuid.uuid4().hex
        now = time.time()
        msgs = []
        for n, m in enumerate(chat.get("messages", [])):
            if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
                continue
            content = str(m.get("content", ""))
            mid = str(m.get("id") or hashlib.sha1(f"{cid}#{n}#{content}".encode()).hexdigest()[:32])
            msg = {"id": mid, "role": m["role"], "content": content,
                   "created": float(m.get("created") or now)}
            if isinstance(m.get("sources"), list):
                msg["sources"] = m["sources"]
            if m.get("model"):
                msg["model"] = str(m["model"])
            if m.get("thinking"):
                msg["thinking"] = str(m["thinking"])
            msgs.append(msg)
        created = float(chat.get("created") or (msgs[0]["created"] if msgs else now))
        out = {"id": cid, "title": str(chat.get("title") or tr("Geïmporteerde chat"))[:200],
               "system": chat.get("system") or None, "created": created,
               "updated": float(chat.get("updated") or created), "messages": msgs}
        if chat.get("pinned"):
            out["pinned"] = True
            out["pin_changed"] = float(chat.get("pin_changed") or out["updated"])
        return out

    def import_chats(self, data):
        if isinstance(data, dict) and "chats" in data:
            items = data["chats"]
        elif isinstance(data, dict):
            items = [data]
        elif isinstance(data, list):
            items = data
        else:
            raise ValueError(tr("Geen geldig exportbestand van docrag."))
        new = merged = skipped = 0
        with self.lock:
            for raw in items:
                chat = self._clean(raw)
                if not chat:
                    skipped += 1
                    continue
                existing = self._load(chat["id"])
                if existing:
                    chat = self._merge([existing, chat])
                    merged += 1
                else:
                    new += 1
                self._write(chat)
        return new, merged, skipped

    def _import_sqlite(self, db_path):
        db = sqlite3.connect(db_path)
        db.row_factory = sqlite3.Row
        n = 0
        try:
            for c in db.execute("SELECT * FROM chats"):
                msgs = []
                for m in db.execute("SELECT * FROM messages WHERE chat_id=? ORDER BY id", (c["id"],)):
                    src = json.loads(m["sources"]) if m["sources"] else []
                    msgs.append({"id": uuid.uuid4().hex, "role": m["role"], "content": m["content"],
                                 "created": m["created"], **({"sources": src} if src else {})})
                self._write({"id": uuid.uuid4().hex, "title": c["title"], "system": c["system"],
                             "created": c["created"], "updated": c["updated"], "messages": msgs})
                n += 1
        except sqlite3.Error:
            pass
        db.close()
        db_path.rename(db_path.with_name(db_path.name + ".geimporteerd"))
        print(tr("{n} chats overgezet uit {db_path_name}", n=n, db_path_name=db_path.name))


def safe_name(text):
    name = re.sub(r"[^\w .-]", "", text, flags=re.U).strip(" .")
    return re.sub(r"\s+", " ", name)[:60] or "chat"


def chats_markdown_zip(export, systems):
    buf = BytesIO()
    used = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for c in export["chats"]:
            day = datetime.fromtimestamp(c.get("created", 0)).strftime("%Y-%m-%d")
            name = f"{day} {safe_name(c.get('title', 'chat'))}"
            base, n = name, 2
            while name in used:
                name, n = f"{base} {n}", n + 1
            used.add(name)
            lines = [f"# {c.get('title', '')}", ""]
            if c.get("system"):
                lines += [tr("Systeem: {systems_get_c_system}", systems_get_c_system=systems.get(c['system'], c['system'])), ""]
            for m in c.get("messages", []):
                when = datetime.fromtimestamp(m.get("created", 0)).strftime("%Y-%m-%d %H:%M")
                who = tr("Gestelde vraag") if m["role"] == "user" else tr("Antwoord")
                lines += [f"## {who} ({when})", "", strip_think(m["content"]), ""]
                if m.get("sources"):
                    lines += [tr("Bronnen:"), ""]
                    lines += [f"{s.get('n', i)}. " + (f"[{s.get('heading') or s['url']}]({s['url']})" if s.get("web")
                                                       else s.get("key", "")) for i, s in enumerate(m["sources"], 1)]
                    lines.append("")
                if m.get("model"):
                    lines += [f"_{m['model']}_", ""]
            z.writestr(f"{name}.md", "\n".join(lines))
    return buf.getvalue()


def cmd_export(cfg, output, markdown):
    data = ChatStore(cfg["chats"]["dir"]).export_all()
    stamp = datetime.now().strftime("%Y-%m-%d")
    if markdown:
        out = output or Path(f"docrag-chats {stamp}.zip")
        out.write_bytes(chats_markdown_zip(data, cfg["systems"]))
    else:
        out = output or Path(f"docrag-chats {stamp}.json")
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    print(tr("{data_count} chats geëxporteerd naar {out}", data_count=data['count'], out=out))


def cmd_import(cfg, path):
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as e:
        sys.exit(tr("Kan {path} niet lezen: {e}", path=path, e=e))
    try:
        new, merged, skipped = ChatStore(cfg["chats"]["dir"]).import_chats(data)
    except ValueError as e:
        sys.exit(str(e))
    print(tr("Klaar: {new} nieuwe chats, {merged} samengevoegd met bestaande, {skipped} overgeslagen.", new=new, merged=merged, skipped=skipped))


# =====================================================================
# Achtergrondtaken (documentatie ophalen, indexeren, model downloaden)
# =====================================================================

class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.state = {"running": False, "kind": None, "title": "", "lines": [], "progress": None,
                      "error": None, "finished": None}

    def log(self, line):
        with self.lock:
            self.state["lines"] = (self.state["lines"] + [str(line)])[-300:]

    def set_result(self, result):
        with self.lock:
            self.state["result"] = result

    def set_progress(self, frac, text=None):
        with self.lock:
            self.state["progress"] = None if frac is None else round(max(0.0, min(1.0, frac)), 4)
            if text is not None:
                self.state["status"] = text

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.state))

    def start(self, kind, title, fn):
        with self.lock:
            if self.state["running"]:
                return False
            self.stop.clear()
            self.state = {"running": True, "kind": kind, "title": title, "lines": [], "progress": None,
                          "status": "", "error": None, "finished": None}

        def runner():
            try:
                fn(self)
            except Exception as e:   # noqa: BLE001 - alles tonen in de interface
                self.log(tr("FOUT: {e}", e=e))
                with self.lock:
                    self.state["error"] = str(e)
            finally:
                with self.lock:
                    self.state["running"] = False
                    self.state["finished"] = time.time()
        threading.Thread(target=runner, daemon=True).start()
        return True


# =====================================================================
# Webserver
# =====================================================================

class Ctx:
    """Alles wat de webserver deelt; wordt bijgewerkt als instellingen veranderen."""

    def __init__(self, cfg, html, app_mode=False):
        self.cfg = cfg
        self.html = html
        self.col = get_collection(cfg)
        self.store = ChatStore(cfg["chats"]["dir"], legacy_db=cfg["index"]["data_dir"] / "chats.db")
        self.job = Job()
        self.query_lock = threading.Lock()
        self.app_mode = app_mode
        self.last_ping = time.monotonic()
        if sync_role(cfg) == "reader":
            cleanup_snapshots(cfg)
        threading.Thread(target=self._sync_loop, daemon=True).start()

    def _sync_loop(self):
        """Op een computer die de index ophaalt: bij het starten en elk half uur kijken."""
        time.sleep(5)
        while True:
            if sync_role(self.cfg) == "reader" and share_dir(self.cfg) and not self.job.snapshot()["running"]:
                self.job.start("sync", tr("Index ophalen uit gedeelde map"), self.sync_job)
            time.sleep(1800)

    def sync_job(self, job):
        target = import_snapshot(self.cfg, log=job.log)
        self.use_current_index(job.log)

    def use_current_index(self, log=print):
        """Schakelt over naar de nieuwste uitgepakte kopie, als die nog niet in gebruik is."""
        cfg = load_config(self.cfg["_path"])
        if cfg["index"]["root"] != self.cfg["index"]["root"]:
            with self.query_lock:
                self.cfg = cfg
                self.col = get_collection(cfg)
            log(tr("Index in gebruik: {self_col_count} stukken.", self_col_count=self.col.count()))

    @property
    def save_path(self):
        p = self.cfg["_path"]
        # Systeemconfig niet overschrijven: dan een eigen config voor deze gebruiker maken.
        return USER_CONFIG if p == SYSTEM_CONFIG or not os.access(p.parent, os.W_OK) else p

    def reload(self, raw):
        save_raw(raw, self.save_path)
        cfg = load_config(self.save_path)
        old_root = self.cfg["index"]["root"]
        with self.query_lock:
            self.cfg = cfg
            if cfg["index"]["root"] != old_root:
                self.col = get_collection(cfg)
        ROUTER.reset()
        self.store.set_dir(cfg["chats"]["dir"])


def public_settings(ctx):
    cfg = ctx.cfg
    servers = []
    for s in cfg["servers"]:
        servers.append({k: s.get(k, "") for k in ("name", "type", "url", "chat_model", "auth", "username", "think",
                                                  "keep_alive", "num_ctx")}
                       | {"has_key": bool(s.get("api_key")), "has_password": bool(s.get("password"))})
    return {
        "version": VERSION,
        "config_path": str(ctx.save_path),
        "setup_done": bool(cfg["general"].get("setup_done")),
        "avoid_busy_gpu": bool(cfg["general"].get("avoid_busy_gpu")),
        "answer_style": answer_style(cfg),
        "websearch": public_websearch(cfg),
        "top_k": cfg["index"].get("top_k", 6),
        "answer_styles": {k: tr(v) for k, v in ANSWER_STYLES.items()},
        "language": cfg["general"].get("language", "") if cfg["general"].get("language") in LANGUAGES else "",
        "languages": LANGUAGES,
        "lang": get_lang(),
        "servers": servers,
        "server_types": SERVER_TYPES,
        "embedding": {"model": cfg["embedding"]["model"], "servers": cfg["embedding"]["servers"]},
        "index_model": index_embed_model(cfg),
        "systems_all": ALL_SYSTEMS,
        "systems": list(cfg["systems"].keys()),
        "man_enabled": bool(cfg["man"].get("enabled")),
        "chats_dir": str(cfg["chats"]["dir"]),
        "index_host": cfg["sync"].get("index_host", ""),
        "index_count": ctx.col.count(),
        "sources": sources_overview(cfg),
        "sync": snapshot_status(cfg),
    }


def clean_server(new, old_by_name):
    """Controleert één server uit het instellingenscherm. Lege sleutel = oude sleutel houden."""
    name = re.sub(r"[^\w .-]", "", str(new.get("name", "")).strip())[:40] or "server"
    kind = new.get("type") if new.get("type") in SERVER_TYPES else "ollama"
    url = str(new.get("url") or default_url(kind)).strip().rstrip("/")
    if not re.match(r"^https?://", url):
        url = "http://" + url
    auth = new.get("auth") if new.get("auth") in ("none", "token", "basic") else "none"
    if kind in ("ollama-cloud", "openai"):
        auth = "token"
    old = old_by_name.get(new.get("orig_name") or name, {})
    out = {"name": name, "type": kind, "url": url, "chat_model": str(new.get("chat_model", "")).strip(),
           "auth": auth}
    if new.get("think") in THINK_CHOICES[1:] and kind != "openai":
        out["think"] = new["think"]
    if str(new.get("keep_alive", "")) in KEEP_CHOICES[1:] and kind == "ollama":
        out["keep_alive"] = str(new["keep_alive"])
    if str(new.get("num_ctx", "")) in CTX_CHOICES[1:] and kind == "ollama":
        out["num_ctx"] = str(new["num_ctx"])
    if auth == "token":
        out["api_key"] = str(new.get("api_key") or "").strip() or old.get("api_key", "")
    if auth == "basic":
        out["username"] = str(new.get("username", "")).strip()
        out["password"] = str(new.get("password") or "") or old.get("password", "")
    return out


def apply_settings(ctx, body):
    raw = json.loads(json.dumps(ctx.cfg["_raw"]))
    if "servers" in body:
        old = {s["name"]: s for s in ctx.cfg["servers"]}
        servers, seen = [], set()
        for s in body["servers"]:
            c = clean_server(s, old)
            while c["name"] in seen:
                c["name"] += "-2"
            seen.add(c["name"])
            servers.append(c)
        raw["servers"] = servers
    if "embedding" in body:
        e = body["embedding"]
        raw["embedding"] = {"model": str(e.get("model") or "bge-m3").strip(),
                            "servers": [str(n) for n in e.get("servers", [])]}
    if "systems" in body:
        raw["systems"] = {k: ALL_SYSTEMS[k] for k in ALL_SYSTEMS if k in body["systems"]}
    if "man_enabled" in body:
        raw.setdefault("man", {"sections": ["1", "5", "8"]})["enabled"] = bool(body["man_enabled"])
    if "chats_dir" in body and str(body["chats_dir"]).strip():
        raw.setdefault("chats", {})["dir"] = str(body["chats_dir"]).strip()
    if "index_host" in body:
        raw.setdefault("sync", {})["index_host"] = str(body["index_host"]).strip()
    if "role" in body and body["role"] in ("maker", "reader", "ssh"):
        raw.setdefault("sync", {})["role"] = body["role"]
    if "share_dir" in body:
        raw.setdefault("sync", {})["share_dir"] = str(body["share_dir"]).strip()
    if "setup_done" in body:
        raw.setdefault("general", {})["setup_done"] = bool(body["setup_done"])
    if "avoid_busy_gpu" in body:
        raw.setdefault("general", {})["avoid_busy_gpu"] = bool(body["avoid_busy_gpu"])
    if "websearch" in body:
        raw["websearch"] = clean_websearch(body["websearch"], raw.get("websearch") or {})
    if "top_k" in body:
        k = int(body["top_k"])
        if not 1 <= k <= 12:
            raise ValueError(tr("Aantal bronnen per vraag moet tussen 1 en 12 liggen."))
        raw.setdefault("index", {})["top_k"] = k
    if "language" in body:
        if body["language"] not in ("", *LANGUAGES):
            raise ValueError(tr("Onbekende taal."))
        raw.setdefault("general", {})["language"] = body["language"]
    if "answer_style" in body:
        if body["answer_style"] not in ANSWER_STYLES:
            raise ValueError(tr("Onbekende lengte van antwoorden."))
        raw.setdefault("general", {})["answer_style"] = body["answer_style"]
    ctx.reload(raw)


def public_websearch(cfg):
    w = web_settings(cfg)
    cloud = next((s["name"] for s in cfg["servers"] if s["type"] == "ollama-cloud" and s.get("api_key")), "")
    return {"provider": w["provider"], "searxng_url": w["searxng_url"], "mode": w["mode"],
            "results": w["results"], "has_key": bool(w["api_key"]), "cloud_server": cloud}


def clean_websearch(new, old):
    """Instellingen voor zoeken op internet uit het instellingenscherm. Lege sleutel = oude houden."""
    if not isinstance(new, dict):
        raise ValueError(tr("Ongeldige instellingen voor zoeken op internet."))
    provider = new.get("provider", "")
    if provider not in WEB_PROVIDERS:
        raise ValueError(tr("Onbekende zoekdienst."))
    url = str(new.get("searxng_url", "")).strip().rstrip("/")
    if url and not re.match(r"^https?://", url):
        url = "http://" + url
    out = {"provider": provider, "searxng_url": url,
           "mode": new.get("mode") if new.get("mode") in WEB_MODES else "manual",
           "results": max(1, min(int(new.get("results", 3) or 3), 6))}
    key = str(new.get("api_key") or "").strip() or old.get("api_key", "")
    if key and not new.get("clear_key"):
        out["api_key"] = key
    return out


def server_from_body(ctx, body):
    old = {s["name"]: s for s in ctx.cfg["servers"]}
    return normalize({"servers": [clean_server(body, old)]})["servers"][0]


def make_handler(ctx):

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, str):
                body = body.encode()
            elif not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                return json.loads(self.rfile.read(n) or b"{}") if n else {}
            except ValueError:
                return None

        def _route(self):
            u = urllib.parse.urlparse(self.path)
            return [p for p in u.path.split("/") if p], urllib.parse.parse_qs(u.query)

        def _local_only(self):
            """Instellingen alleen vanaf deze computer wijzigen."""
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._send(403, {"error": tr("Instellingen kun je alleen op deze computer zelf wijzigen.")})
                return False
            return True

        # ---------- GET ----------
        def do_GET(self):
            ctx.last_ping = time.monotonic()
            parts, qs = self._route()
            cfg = ctx.cfg
            if not parts:
                return self._send(200, ctx.html, "text/html; charset=utf-8")
            if parts == ["api", "config"]:
                try:
                    s = active_chat_server(cfg)
                    server = {"name": s["name"], "model": s["chat_model"]}
                except AIError:
                    server = None
                return self._send(200, {
                    "app": "docrag", "version": VERSION, "lang": get_lang(),
                    "websearch": {k: v for k, v in public_websearch(ctx.cfg).items() if k in ("provider", "mode")},
                    "systems": [{"id": k, "label": v} for k, v in cfg["systems"].items()],
                    "server": server, "setup_done": bool(cfg["general"].get("setup_done")),
                    "index_count": ctx.col.count()})
            if parts == ["api", "i18n"]:
                return self._send(200, {"lang": get_lang(), "catalog": catalog(get_lang())})
            if parts == ["api", "ping"]:
                return self._send(200, {"ok": True})
            if parts == ["api", "settings"]:
                return self._send(200, public_settings(ctx))
            if parts == ["api", "job"]:
                return self._send(200, ctx.job.snapshot())
            if parts == ["api", "memory"]:
                return self._send(200, {"servers": memory_status(cfg)})
            if parts == ["api", "chats"]:
                return self._send(200, ctx.store.list())
            if parts == ["api", "export"]:
                data = ctx.store.export_all()
                stamp = datetime.now().strftime("%Y-%m-%d")
                if (qs.get("format") or [""])[0] == "md":
                    body, fname, ctype = chats_markdown_zip(data, cfg["systems"]), f"docrag-chats {stamp}.zip", "application/zip"
                else:
                    body = json.dumps(data, ensure_ascii=False, indent=1).encode()
                    fname, ctype = f"docrag-chats {stamp}.json", "application/json"
                return self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{fname}"'})
            if len(parts) == 3 and parts[:2] == ["api", "chats"]:
                chat = ctx.store.get(parts[2])
                if not chat:
                    return self._send(404, {"error": tr("niet gevonden")})
                info = {k: v for k, v in chat.items() if k != "messages"}
                return self._send(200, {"chat": info, "messages": chat["messages"]})
            if parts == ["api", "doc"]:
                path = resolve_key(cfg, (qs.get("key") or [""])[0])
                if not path:
                    return self._send(404, {"error": tr("bronbestand staat niet op deze machine")})
                return self._send(200, read_doc(path), "text/plain; charset=utf-8")
            self._send(404, {"error": tr("niet gevonden")})

        # ---------- POST ----------
        def do_POST(self):
            ctx.last_ping = time.monotonic()
            parts, _ = self._route()
            body = self._body()
            if parts == ["api", "chats"]:
                return self._send(200, {"id": ctx.store.create((body or {}).get("system") or None)})
            if len(parts) == 4 and parts[:2] == ["api", "chats"] and parts[3] == "messages":
                return self._ask(parts[2], body or {})
            if parts == ["api", "import"]:
                try:
                    new, merged, skipped = ctx.store.import_chats(body)
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, {"new": new, "merged": merged, "skipped": skipped})

            # Instellingen en taken: alleen lokaal
            if parts[:1] == ["api"] and parts[1:2] and parts[1] in ("settings", "test-server", "check-embedding",
                                                                   "job", "job-stop", "sources", "memory",
                                                                   "shutdown", "websearch-test"):
                if not self._local_only():
                    return
            if parts == ["api", "websearch-test"]:
                try:
                    test = dict(ctx.cfg)
                    test["websearch"] = clean_websearch(body or {}, ctx.cfg.get("websearch") or {})
                    if not test["websearch"]["provider"]:
                        return self._send(200, {"ok": False, "error": tr("Kies eerst een zoekdienst.")})
                    found = web_search(test, "nixos-rebuild switch")
                    return self._send(200, {"ok": bool(found), "titles": [r["title"] for r in found],
                                            "error": "" if found else tr("Geen resultaten.")})
                except (AIError, ValueError) as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if parts == ["api", "shutdown"]:
                # Een nieuwere 'docrag app' vraagt een oude server om te stoppen (na een update).
                if ctx.job.snapshot()["running"]:
                    return self._send(409, {"error": tr("Er loopt nog een taak.")})
                self._send(200, {"ok": True})
                threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
                return
            if parts == ["api", "settings"]:
                if not isinstance(body, dict):
                    return self._send(400, {"error": tr("ongeldige gegevens")})
                try:
                    apply_settings(ctx, body)
                except (OSError, ValueError) as e:
                    return self._send(500, {"error": tr("Opslaan mislukt: {e}", e=e)})
                return self._send(200, public_settings(ctx))
            if parts == ["api", "test-server"]:
                server = server_from_body(ctx, body or {})
                try:
                    models = list_models(server)
                    verify_access(server)
                    return self._send(200, {"ok": True, "models": models})
                except AIError as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if parts == ["api", "check-embedding"]:
                model = (body or {}).get("model") or ctx.cfg["embedding"]["model"]
                out = []
                for s in ctx.cfg["servers"]:
                    item = {"name": s["name"], "type": s["type"]}
                    try:
                        item["available"] = model_available(s, model)
                        item["reachable"] = True
                    except AIError as e:
                        item.update(reachable=False, available=False, error=str(e))
                    out.append(item)
                return self._send(200, {"model": model, "servers": out})
            if parts == ["api", "job"]:
                return self._start_job(body or {})
            if parts[:2] == ["api", "sources"] and len(parts) == 3:
                return self._sources(parts[2], body or {})
            if parts == ["api", "job-stop"]:
                ctx.job.stop.set()
                return self._send(200, {"ok": True})
            if parts == ["api", "memory", "free"]:
                freed = free_memory(ctx.cfg, everything=bool((body or {}).get("all")))
                return self._send(200, {"freed": freed, "servers": memory_status(ctx.cfg)})
            self._send(404, {"error": tr("niet gevonden")})

        def _sources(self, action, body):
            try:
                if action == "discover":
                    url = str(body.get("url", "")).strip()
                    if not url:
                        return self._send(400, {"error": tr("Vul een link in.")})
                    return self._start_job({"kind": "discover", "url": url})
                raw = json.loads(json.dumps(ctx.cfg["_raw"]))
                if action in ("add", "delete", "max-pages") and sync_role(ctx.cfg) == "reader":
                    return self._send(409, {"error": tr("Deze computer haalt de index uit een gedeelde map. "
                                                     "Bronnen toevoegen of verwijderen doe je op de computer die indexeert.")})
                if action == "add":
                    taken = {s["name"] for _, s in configured_sources(ctx.cfg)}
                    kind, entry = source_entry(body, taken)
                    raw_add_source(raw, kind, entry)
                    ctx.reload(raw)
                    self._start_job({"kind": "source", "name": entry["name"]}, reply=False)
                    return self._send(200, public_settings(ctx) | {"added": entry["name"]})
                if action == "toggle":
                    name, on = str(body.get("name")), bool(body.get("enabled"))
                    if sync_role(ctx.cfg) == "reader":
                        off = set(raw.setdefault("sync", {}).get("disabled_sources", []))
                        off.discard(name) if on else off.add(name)
                        raw["sync"]["disabled_sources"] = sorted(off)
                    elif not raw_set_enabled(raw, name, on):
                        return self._send(404, {"error": tr("bron niet gevonden")})
                    ctx.reload(raw)
                    return self._send(200, public_settings(ctx))
                if action == "delete":
                    name = str(body.get("name"))
                    if ctx.job.snapshot()["running"]:
                        return self._send(409, {"error": tr("Wacht tot de lopende taak klaar is.")})
                    raw_remove_source(raw, name)
                    ctx.reload(raw)
                    purge_source_data(ctx.cfg, name, ctx.col)
                    return self._send(200, public_settings(ctx))
                if action == "max-pages":
                    for s in raw.get("web", []):
                        if s.get("name") == body.get("name"):
                            s["max_pages"] = max(10, min(int(body.get("max_pages") or 2000), 50000))
                    ctx.reload(raw)
                    return self._send(200, public_settings(ctx))
            except (ValueError, OSError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(404, {"error": tr("niet gevonden")})

        def _start_job(self, body, reply=True):
            kind = body.get("kind")
            cfg = ctx.cfg
            if kind in ("update", "index", "rebuild", "source") and sync_role(cfg) == "reader":
                msg = tr("Deze computer haalt de index uit een gedeelde map en indexeert niet zelf.")
                return self._send(409, {"error": msg}) if reply else None
            if kind == "sync":
                if sync_role(cfg) != "reader":
                    return self._send(400, {"error": tr("Alleen voor een computer die de index ophaalt.")})
                fn, title = ctx.sync_job, tr("Index ophalen uit gedeelde map")
            elif kind == "publish":
                def fn(job):
                    publish_snapshot(ctx.cfg, job.log)
                title = tr("Index delen")
            elif kind == "discover":
                url = body["url"]

                def fn(job):
                    import docrag_web
                    job.log(tr("Documentatie zoeken vanaf {url}", url=url))
                    try:
                        cands = docrag_web.discover(url, log=job.log, stop=job.stop)
                    except docrag_web.WebError as e:
                        raise RuntimeError(str(e))
                    for c in cands:
                        c["name"] = docrag_web.suggest_name(c)
                        c.pop("preview", None) if c.get("text_len", 0) < 50 else None
                    job.set_result({"candidates": cands})
                    job.log(tr("Klaar: {len_cands} mogelijke bron(nen) gevonden.", len_cands=len(cands)) if cands else
                            tr("Geen documentatie gevonden. Probeer de link van de documentatiesite of de git-repo zelf."))
                title = tr("Documentatie zoeken")
            elif kind == "source":
                name = body.get("name")

                def fn(job):
                    cmd_fetch(ctx.cfg, log=job.log, only=name,
                              progress=lambda n, t: job.set_progress(n / t if t else None, f"{n} pagina's"),
                              stop=job.stop)
                    job.log("")
                    job.set_progress(None, tr("indexeren"))
                    ctx.col = cmd_index(ctx.cfg, col=ctx.col, log=job.log,
                                        progress=lambda f, s: job.set_progress(f, tr("indexeren: ") + s),
                                        stop=job.stop, on_collection=lambda c: setattr(ctx, "col", c))
                    if not job.stop.is_set():
                        maybe_publish(ctx.cfg, job.log)
                title = tr("Bron {name} ophalen en indexeren", name=name)
            elif kind in ("update", "index", "rebuild"):
                def fn(job):
                    if kind == "update":
                        cmd_fetch(ctx.cfg, log=job.log, stop=job.stop)
                    job.log("")
                    ctx.col = cmd_index(ctx.cfg, rebuild=kind == "rebuild", col=ctx.col, log=job.log,
                                        progress=lambda f, s: job.set_progress(f, s),
                                        stop=job.stop, on_collection=lambda c: setattr(ctx, "col", c))
                    if not job.stop.is_set():
                        maybe_publish(ctx.cfg, job.log)
                title = {"update": tr("Documentatie ophalen en indexeren"), "index": tr("Indexeren"),
                         "rebuild": tr("Index opnieuw opbouwen")}[kind]
            elif kind == "pull-model":
                server = next((s for s in cfg["servers"] if s["name"] == body.get("server")), None)
                model = str(body.get("model") or "").strip()
                if not server or not model:
                    return self._send(400, {"error": tr("server of model ontbreekt")})

                def fn(job):
                    job.log(tr("Model {model} downloaden op {server_name}...", model=model, server_name=server['name']))
                    last = [""]

                    def prog(status, frac):
                        job.set_progress(frac, status)
                        if status != last[0] and not status.startswith("pulling"):
                            job.log("  " + status)
                        last[0] = status
                    pull_model(server, model, prog)
                    job.set_progress(1)
                    job.log(tr("Klaar."))
                title = tr("Model {model} downloaden", model=model)
            else:
                return self._send(400, {"error": tr("onbekende taak")})
            if not ctx.job.start(kind, title, fn):
                return self._send(409, {"error": tr("Er loopt al een taak.")}) if reply else None
            return self._send(200, ctx.job.snapshot()) if reply else None

        # ---------- PATCH / DELETE ----------
        def do_PATCH(self):
            parts, _ = self._route()
            if len(parts) == 3 and parts[:2] == ["api", "chats"]:
                body = self._body() or {}
                body = {k: v for k, v in body.items() if k in ("title", "system", "pinned")}
                if "system" in body:
                    body["system"] = body["system"] or None
                if "title" in body:
                    body["title"] = str(body["title"])[:200]
                ctx.store.update(parts[2], **body)
                return self._send(200, {"ok": True})
            self._send(404, {"error": tr("niet gevonden")})

        def do_DELETE(self):
            parts, _ = self._route()
            if len(parts) == 3 and parts[:2] == ["api", "chats"]:
                ctx.store.delete(parts[2])
                return self._send(200, {"ok": True})
            self._send(404, {"error": tr("niet gevonden")})

        # ---------- vraag beantwoorden ----------
        def _ask(self, chat_id, body):
            cfg, store = ctx.cfg, ctx.store
            chat = store.get(chat_id)
            question = (body.get("question") or "").strip()
            if not chat or not question:
                return self._send(400, {"error": tr("chat of vraag ontbreekt")})
            system = body.get("system", chat.get("system")) or None
            if system and system not in cfg["systems"]:
                system = None
            if body.get("replace_from"):
                if not store.truncate(chat_id, body["replace_from"]):
                    return self._send(409, {"error": tr("Dit bericht bestaat niet meer. Open de chat opnieuw.")})
                chat = store.get(chat_id)
            history = []
            for m in chat["messages"]:
                if m.get("error"):          # mislukt antwoord: die vraag en dat antwoord niet meesturen
                    if history and history[-1]["role"] == "user":
                        history.pop()
                    continue
                history.append({"role": m["role"], "content": strip_think(m["content"])})

            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            def emit(obj):
                self.wfile.write((json.dumps(obj) + "\n").encode())
                self.wfile.flush()

            extra = {"system": system}
            if not chat["messages"]:
                extra["title"] = question[:60] + ("…" if len(question) > 60 else "")
            user_id = store.add_message(chat_id, "user", question, **extra)

            answer, thinking, sources, model, client_gone, failed = "", "", [], None, False, False
            try:
                emit({"type": "user", "id": user_id})
                asked_web = bool(body.get("web")) and bool(web_settings(cfg)["provider"])
                hits = []
                if ctx.col.count() == 0 and not asked_web:
                    snap = ctx.job.snapshot()
                    if snap["running"] and snap["kind"] == "rebuild":
                        raise AIError(tr("De index wordt opnieuw opgebouwd en is nog leeg. Probeer het over een paar minuten opnieuw."))
                    raise AIError(tr("De index is nog leeg. Open Instellingen en kies 'Documentatie ophalen en indexeren'."))
                if ctx.col.count():
                    prev = [m["content"] for m in history if m["role"] == "user"][-1:]
                    with ctx.query_lock:
                        hits = retrieve(cfg, ctx.col, "\n".join(prev + [question]), system)
                if needs_web(cfg, hits, asked_web):
                    emit({"type": "status", "text": tr("Zoeken op internet…")})
                    try:
                        label_q = cfg["systems"].get(system) if system else ""
                        hits = merge_hits(hits, web_hits(cfg, (web_query(question, history) + " " + label_q).strip()))
                    except AIError as e:      # internet lukt niet: verder met de eigen documentatie
                        emit({"type": "note", "text": tr("Zoeken op internet mislukt: {e}", e=e)})
                sources = source_info(hits)
                emit({"type": "sources", "sources": sources})
                if not hits:
                    answer = tr("Ik vond niets in de documentatie voor dit systeem.")
                    emit({"type": "token", "text": answer})
                else:
                    label = cfg["systems"].get(system) if system else None
                    snap = ctx.job.snapshot()
                    indexing = snap["running"] and snap["kind"] in ("update", "index", "rebuild", "source")
                    server, gen = start_answer(cfg, question, hits, history, label, indexing=indexing)
                    model = model_label(server)
                    emit({"type": "model", "model": model})
                    for kind, t in gen:
                        if kind == "rethink":      # wat als antwoord leek, was gedachtegang
                            thinking += t
                            answer = ""
                        elif kind == "thinking":
                            thinking += t
                        else:
                            answer += t
                        try:
                            emit({"type": {"thinking": "thinking", "rethink": "rethink"}.get(kind, "token"), "text": t})
                        except (BrokenPipeError, ConnectionResetError):
                            client_gone = True
                            break
                if not client_gone:
                    emit({"type": "done"})
            except AIError as e:
                failed = not answer
                answer = answer or tr("Fout: {e}", e=e)
                try:
                    emit({"type": "error", "message": str(e)})
                except OSError:
                    pass
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:   # noqa: BLE001 - nooit een vraag zonder melding laten hangen
                failed = not answer
                msg = tr("Onverwachte fout: {e___class_____name}: {e}", e___class_____name=e.__class__.__name__, e=e)
                if "does not exist" in str(e):
                    msg = tr("De index wordt op dit moment opnieuw opgebouwd. Probeer het zo nog eens.")
                try:
                    emit({"type": "error", "message": msg})
                except OSError:
                    pass
                answer = answer or tr("Fout: {e}", e=msg)
            if answer or thinking:
                store.add_message(chat_id, "assistant", answer or tr("(alleen nagedacht, geen antwoord)"), sources, model,
                                  thinking=thinking or None, error=failed)

    return Handler


def build_server(cfg, host, port, app_mode=False):
    html_path = HERE / "docrag.html"
    if not html_path.exists():
        sys.exit(tr("{html_path} ontbreekt (moet naast docrag.py staan).", html_path=html_path))
    ctx = Ctx(cfg, html_path.read_text("utf-8"), app_mode)
    srv = ThreadingHTTPServer((host, port), make_handler(ctx))
    srv.daemon_threads = True
    return srv, ctx


def cmd_serve(cfg, host, port):
    srv, ctx = build_server(cfg, host, port)
    if ctx.col.count() == 0:
        print(tr("Let op: de index is leeg. Open de webinterface en ga naar Instellingen."))
    print(tr("docrag {VERSION} draait op http://{host}:{port}  (Ctrl+C om te stoppen)", VERSION=VERSION, host=host, port=port))
    print(tr("Config: {cfg__path}\nChats in: {cfg_chats_dir}", cfg__path=cfg['_path'], cfg_chats_dir=cfg['chats']['dir']))
    if os.environ.get("INVOCATION_ID"):     # gestart door systemd: na een update zelf herstarten
        threading.Thread(target=_restart_after_update, args=(ctx,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()


def _restart_after_update(ctx):
    """Is docrag.py vervangen (nieuwe versie geïnstalleerd), dan stoppen met een foutcode, zodat
    systemd (Restart=on-failure) de nieuwe versie start. Wacht tot een lopende taak klaar is."""
    me = Path(__file__)
    try:
        start = me.stat().st_mtime
    except OSError:
        return
    while True:
        time.sleep(30)
        try:
            changed = me.stat().st_mtime != start
        except OSError:
            continue        # bestand wordt net vervangen
        if changed and not ctx.job.snapshot()["running"]:
            print(tr("Nieuwe versie geïnstalleerd; docrag start opnieuw."), flush=True)
            os._exit(75)

# =====================================================================
# Desktop-app
# =====================================================================

def docrag_running(port):
    """Versie van de docrag-server op deze poort, of None als er geen draait."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=1.5) as r:
            d = json.load(r)
            return (d.get("version") or "?") if d.get("app") == "docrag" else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def replace_old_server(port, old):
    """Na een update draait soms nog de oude versie. Herstart de webdienst, of vraag de oude server te stoppen.
    Geeft True als de poort daarna vrij is of de nieuwe versie draait."""
    print(tr("Er draait nog docrag {old}; overschakelen naar {new}...", old=old, new=VERSION))
    try:
        active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "docrag-web.service"],
                                stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        active = False
    if active:
        subprocess.run(["systemctl", "--user", "restart", "docrag-web.service"], check=False, stderr=subprocess.DEVNULL)
    else:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=3).read()
        except (urllib.error.URLError, OSError):
            pass       # oude versie zonder /api/shutdown, of er loopt nog een taak
    for _ in range(40):
        time.sleep(0.25)
        v = docrag_running(port)
        if v is None or v == VERSION:
            return True
    return False


# Rechtermuisknopmenu in het app-venster. pywebview zet dat menu op GTK helemaal uit.
# docrag haalt die blokkade weg en laat alleen tekstacties zien: kopiëren, plakken, alles selecteren enz.
# Navigeren, herladen en "Element inspecteren" blijven weg.
MENU_ACTIONS = ("COPY", "CUT", "PASTE", "PASTE_AS_PLAIN_TEXT", "DELETE", "SELECT_ALL",
                "COPY_LINK_TO_CLIPBOARD", "SPELLING_GUESS", "NO_GUESSES_FOUND", "IGNORE_SPELLING",
                "LEARN_SPELLING", "INSERT_EMOJI", "UNICODE", "INPUT_METHODS", "NO_ACTION")


def filter_context_menu(menu, webkit):
    """Houdt alleen tekstacties over. Geeft True terug als er niets overblijft (dan geen menu)."""
    keep = {getattr(webkit.ContextMenuAction, a) for a in MENU_ACTIONS
            if hasattr(webkit.ContextMenuAction, a)}
    sep = webkit.ContextMenuAction.NO_ACTION
    for item in list(menu.get_items()):
        if item.get_stock_action() not in keep:
            menu.remove(item)
    # losse, dubbele of overbodige scheidingslijnen weghalen
    prev_sep = True
    for item in list(menu.get_items()):
        is_sep = item.is_separator() or item.get_stock_action() == sep
        if is_sep and prev_sep:
            menu.remove(item)
        else:
            prev_sep = is_sep
    items = menu.get_items()
    while items and (items[-1].is_separator() or items[-1].get_stock_action() == sep):
        menu.remove(items[-1])
        items = menu.get_items()
    return not items


def enable_context_menu(window):
    """Draait in een eigen thread zodra pywebview start; doet alleen iets op GTK/WebKit."""
    try:
        if not window.events.shown.wait(30):
            return
        from gi.repository import GLib, GObject, Gtk   # versies zijn al gekozen door pywebview
        from gi.repository import WebKit2 as webkit
    except Exception:   # noqa: BLE001 - geen GTK (bijv. Qt): niets doen
        return

    def find_view(widget):
        if isinstance(widget, webkit.WebView):
            return widget
        if isinstance(widget, Gtk.Container):
            for child in widget.get_children():
                found = find_view(child)
                if found:
                    return found
        return None

    def install():
        try:
            native = getattr(window, "native", None)
            view = find_view(native) if native is not None else None
            if view is None:
                return False
            sid = GObject.signal_lookup("context-menu", webkit.WebView)
            while True:   # de blokkade(s) van pywebview loskoppelen
                hid = GObject.signal_handler_find(view, GObject.SignalMatchType.ID, sid, 0, None, None, None)
                if not hid:
                    break
                GObject.signal_handler_disconnect(view, hid)
            view.connect("context-menu", lambda _v, menu, *_a: filter_context_menu(menu, webkit))
        except Exception:   # noqa: BLE001
            pass
        return False   # eenmalig

    GLib.idle_add(install)


def open_window(url, data_dir):
    """Opent een eigen venster. Geeft True terug als het venster blokkeert tot het sluit."""
    try:
        import webview   # pywebview (GTK/WebKit of Qt)
        # text_select: tekst selecteren/kopiëren (ook voor voorleessoftware zoals VoxFox);
        # zoomable: inzoomen met Ctrl+plus/min. Beide staan in pywebview standaard uit.
        win = webview.create_window("docrag", url, width=1200, height=820, min_size=(420, 500),
                                    text_select=True, zoomable=True)
        webview.start(enable_context_menu, win, private_mode=False, storage_path=str(data_dir / "webview"))
        return True
    except Exception as e:   # noqa: BLE001 - geen pywebview of geen GTK: browser gebruiken
        print(tr("Eigen venster niet beschikbaar ({e___class_____name}); browser in app-modus gebruiken.", e___class_____name=e.__class__.__name__))
    for exe in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                "brave-browser", "microsoft-edge", "vivaldi"):
        path = shutil.which(exe)
        if path:
            subprocess.Popen([path, f"--app={url}", "--class=docrag", "--window-size=1200,820"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return False
    if shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        print(tr("Open in je browser: {url}", url=url))
    return False


def cmd_app(cfg, port):
    data_dir = cfg["index"]["data_dir"]
    running = docrag_running(port)
    if running and running != VERSION:
        replace_old_server(port, running)
        running = docrag_running(port)
    if running == VERSION:
        # Webserver draait al (bijv. docrag-web.service): alleen een venster openen.
        open_window(f"http://127.0.0.1:{port}/", data_dir)
        return
    try:
        srv, ctx = build_server(cfg, "127.0.0.1", port, app_mode=True)
    except OSError:
        srv, ctx = build_server(cfg, "127.0.0.1", 0, app_mode=True)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if open_window(url, data_dir):
        srv.shutdown()
        return
    # Browservenster: blijf draaien zolang de pagina open is (die pingt elke 20 s).
    try:
        # time.monotonic() staat stil tijdens slaapstand: na het ontwaken telt die tijd niet mee.
        while time.monotonic() - ctx.last_ping < APP_IDLE_EXIT or ctx.job.snapshot()["running"]:
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    srv.shutdown()


# =====================================================================
# Start
# =====================================================================

def _early_language():
    """Taal voor de terminal bepalen voordat de opdracht is ingelezen (voor --help)."""
    path = None
    if "-c" in sys.argv[:-1]:
        path = sys.argv[sys.argv.index("-c") + 1]
    elif "--config" in sys.argv[:-1]:
        path = sys.argv[sys.argv.index("--config") + 1]
    else:
        env = os.environ.get("DOCRAG_CONFIG")
        for p in ([Path(env)] if env else []) + [USER_CONFIG, SYSTEM_CONFIG, HERE / "sources.toml"]:
            if p.exists():
                path = p
                break
    try:
        set_lang(read_raw(path).get("general", {}).get("language", "") if path else "")
    except (OSError, ValueError):
        set_lang("")


def main():
    _early_language()
    ap = argparse.ArgumentParser(prog="docrag", description=tr("Offline vraagbaak over Linux-documentatie"))
    ap.add_argument("-c", "--config", type=Path, help=tr("pad naar sources.toml"))
    ap.add_argument("--version", action="version", version=f"docrag {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    apl = sub.add_parser("app", help=tr("app-venster openen"))
    apl.add_argument("--port", type=int, default=8484)
    sub.add_parser("fetch")
    ix = sub.add_parser("index")
    ix.add_argument("--rebuild", action="store_true", help=tr("index helemaal opnieuw opbouwen"))
    sub.add_parser("update")
    pl = sub.add_parser("pull-index")
    pl.add_argument("--from", dest="host", help=tr("ssh-naam van de machine met de index"))
    pl.add_argument("--force", action="store_true", help=tr("ook als docrag draait"))
    ask = sub.add_parser("ask")
    ask.add_argument("question", nargs="*")
    ask.add_argument("--system", help="debian, ubuntu, fedora, nixos")
    ask.add_argument("-s", "--source", help=tr("alleen zoeken in één bron, bv. nixpkgs of man"))
    ask.add_argument("--context", action="store_true", help=tr("toon de gevonden stukken"))
    ask.add_argument("--web", action="store_true", help=tr("ook op internet zoeken (zoekdienst instellen in de app)"))
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default="127.0.0.1", help=tr("0.0.0.0 voor bereik in je netwerk"))
    sv.add_argument("--port", type=int, default=8484)
    ex = sub.add_parser("export-chats")
    ex.add_argument("-o", "--output", type=Path)
    ex.add_argument("--markdown", action="store_true", help=tr("leesbare Markdown-bestanden in een zip"))
    im = sub.add_parser("import-chats")
    im.add_argument("file", type=Path)
    sub.add_parser("stats")
    sub.add_parser("init", help=tr("eigen config aanmaken in ~/.config/docrag"))
    asrc = sub.add_parser("add-source", help=tr("documentatie zoeken vanaf een link en als bron toevoegen"))
    asrc.add_argument("url")
    asrc.add_argument("--name")
    asrc.add_argument("--pick", type=int, help=tr("nummer van de kandidaat (anders wordt het gevraagd)"))
    asrc.add_argument("--system", action="append", default=[], help=tr("debian/ubuntu/fedora/nixos (mag vaker)"))
    asrc.add_argument("--max-pages", type=int, default=2000)
    asrc.add_argument("-y", "--yes", action="store_true", help=tr("aanbevolen kandidaat zonder vragen"))
    sub.add_parser("publish", help=tr("index als kopie in de gedeelde map zetten"))
    mem = sub.add_parser("memory", help=tr("welke modellen staan in het videogeheugen; --free om vrij te geven"))
    mem.add_argument("--free", action="store_true", help=tr("modellen van docrag vrijgeven"))
    mem.add_argument("--all", action="store_true", help=tr("met --free: alle modellen vrijgeven"))
    sy = sub.add_parser("sync", help=tr("index ophalen (uit gedeelde map, of via ssh)"))
    sy.add_argument("--force", action="store_true")
    a = ap.parse_args()

    if a.cmd == "init":
        return cmd_init()
    cfg = load_config(a.config or default_config_path())
    cfg["index"]["data_dir"].mkdir(parents=True, exist_ok=True)
    try:
        if a.cmd == "app":
            cmd_app(cfg, a.port)
        elif a.cmd in ("fetch", "index", "update", "add-source") and sync_role(cfg) == "reader":
            sys.exit(tr("Deze computer haalt de index uit {share_dir_cfg}. Gebruik: docrag sync", share_dir_cfg=share_dir(cfg)))
        elif a.cmd == "fetch":
            cmd_fetch(cfg)
        elif a.cmd == "index":
            cmd_index(cfg, a.rebuild)
            maybe_publish(cfg)
        elif a.cmd == "update":
            cmd_fetch(cfg)
            cmd_index(cfg)
            maybe_publish(cfg)
        elif a.cmd == "memory":
            if a.free:
                freed = free_memory(cfg, everything=a.all)
                print(tr("Vrijgegeven: ") + (", ".join(freed) if freed else tr("niets (er stond niets van docrag in het geheugen)")))
            for item in memory_status(cfg):
                print(f"{item['server']} ({item['url']}):" + (tr(" niet bereikbaar ({item_error})", item_error=item['error']) if item["error"] else ""))
                for m in item["models"]:
                    gpu = tr("{m_size_vram_10737418:.1f} GB op GPU", m_size_vram_10737418=m['size_vram'] / 1073741824) if m["size_vram"] else tr("op CPU")
                    print(tr("  {m_name}: {m_size_1073741824:.1f} GB, {gpu}", m_name=m['name'], m_size_1073741824=m['size'] / 1073741824, gpu=gpu) + ("  (docrag)" if m["docrag"] else ""))
                if not item["error"] and not item["models"]:
                    print(tr("  geen modellen in het geheugen"))
        elif a.cmd == "publish":
            try:
                publish_snapshot(cfg)
            except ValueError as e:
                sys.exit(str(e))
        elif a.cmd == "sync":
            if sync_role(cfg) == "reader":
                try:
                    import_snapshot(cfg, force=a.force)
                except ValueError as e:
                    sys.exit(str(e))
            elif sync_role(cfg) == "ssh":
                cmd_pull_index(cfg, None, a.force)
            else:
                print(tr("Deze computer maakt zelf de index. Gebruik 'docrag update' (en 'docrag publish' om te delen)."))
        elif a.cmd == "pull-index":
            cmd_pull_index(cfg, a.host, a.force)
        elif a.cmd == "ask":
            cmd_ask(cfg, " ".join(a.question), a.system, a.source, a.context, a.web)
        elif a.cmd == "serve":
            cmd_serve(cfg, a.host, a.port)
        elif a.cmd == "export-chats":
            cmd_export(cfg, a.output, a.markdown)
        elif a.cmd == "import-chats":
            cmd_import(cfg, a.file)
        elif a.cmd == "stats":
            cmd_stats(cfg)
        elif a.cmd == "add-source":
            cmd_add_source(cfg, a.url, a.name, a.pick, a.system, a.max_pages, a.yes)
    except AIError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        sys.stderr.close()
        sys.exit(0)
