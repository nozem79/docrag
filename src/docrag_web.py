# docrag - https://github.com/nozem79/docrag
# Copyright (C) 2026 Daniel Vos
# SPDX-License-Identifier: GPL-3.0-or-later
"""docrag_web - documentatie van websites vinden en ophalen.

Twee delen:
- crawl_site(): haalt de pagina's van één documentatiebron op en bewaart ze als Markdown.
- discover(): zoekt vanaf een willekeurige link (homepage, docs-site of git-repo) waar de
  documentatie staat en geeft kandidaten terug om uit te kiezen.
"""

import gzip
from collections import deque

from docrag_i18n import tr
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from pathlib import Path

UA = "docrag (offline Linux help desk; +https://github.com/nozem79/docrag)"
MAX_BYTES = 6 * 1024 * 1024
DELAY = 0.6                    # seconden tussen verzoeken naar dezelfde host
MIN_TEXT = 200                 # minder tekst dan dit: pagina niet bewaren

DOC_WORDS = ("docs", "documentation", "documentatie", "doc", "manual", "handbook", "handboek",
             "guide", "handleiding", "user guide", "wiki", "help", "reference", "learn", "tutorial",
             "getting started", "get started", "knowledge base", "kb")
BAD_WORDS = ("blog", "news", "nieuws", "forum", "community", "discuss", "chat", "download", "pricing",
             "prijzen", "shop", "store", "login", "sign in", "signup", "register", "careers", "jobs",
             "donate", "sponsor", "twitter", "x.com", "mastodon", "facebook", "youtube", "linkedin",
             "reddit", "discord", "matrix.to", "issues", "pulls", "releases")
DOC_HOST_PREFIX = ("docs.", "doc.", "wiki.", "manual.", "help.", "handbook.", "guide.", "learn.", "developer.")
DOC_HOSTS = ("readthedocs.io", "readthedocs.org", "gitbook.io", "github.io")
GIT_HOSTS = ("github.com", "gitlab.com", "codeberg.org", "bitbucket.org", "salsa.debian.org",
             "gitlab.gnome.org", "invent.kde.org", "sr.ht", "git.sr.ht", "pagure.io", "forge.fedoraproject.org")
DOC_DIRS = ("docs", "doc", "documentation", "Documentation", "manual", "man", "guide", "handbook",
            "wiki", "website/docs", "site/docs", "content/docs", "src/docs", "docs/src", "book", "user-guide")
DOC_EXTS = (".md", ".markdown", ".rst", ".adoc", ".asciidoc")
SKIP_EXT = re.compile(r"\.(png|jpe?g|gif|svg|webp|ico|css|js|mjs|map|woff2?|ttf|eot|zip|tar|gz|bz2|xz|7z|"
                      r"deb|rpm|exe|dmg|iso|pdf|epub|mp[34]|webm|ogg|wav|json|xml|rss|atom|csv)$", re.I)
SKIP_PATH = re.compile(r"/(_sources|_static|_images|_downloads|genindex|search|py-modindex|tags?|blog|news|"
                       r"login|signin|signup|edit|history|raw|print|feed|rss|changelog-archive)(/|$|\.)", re.I)
LANGS = {"de", "fr", "es", "it", "pt", "pt-br", "pt_br", "ru", "ja", "zh", "zh-cn", "zh_cn", "zh-tw", "zh_tw",
         "ko", "pl", "tr", "cs", "uk", "sv", "fi", "da", "no", "nb", "hu", "el", "ar", "he", "id", "vi",
         "th", "fa", "ro", "bg", "sk", "sl", "hr", "sr", "lt", "lv", "et", "ca", "eu", "gl", "es-es", "fr-fr",
         "de-de", "ja-jp", "ko-kr", "ru-ru", "it-it", "hi", "bn"}


class WebError(Exception):
    pass


# =====================================================================
# Ophalen: één verzoek, robots.txt, tempo
# =====================================================================

class Fetcher:
    def __init__(self, stop=None, delay=DELAY):
        self.stop = stop
        self.delay = delay
        self.last = {}
        self.robots = {}
        self.lock = threading.Lock()

    def _wait(self, host):
        with self.lock:
            wait = self.last.get(host, 0) + self.delay - time.time()
            self.last[host] = max(time.time(), self.last.get(host, 0) + self.delay)
        if wait > 0:
            time.sleep(wait)

    def allowed(self, url):
        p = urllib.parse.urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        rp = self.robots.get(base)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                status, _, body, _ = self.get(base + "/robots.txt", check_robots=False, timeout=10)
                rp.parse(body.decode("utf-8", "replace").splitlines() if status == 200 else [])
            except WebError:
                rp.parse([])
            self.robots[base] = rp
        return rp.can_fetch(UA, url) and rp.can_fetch("*", url)

    def sitemaps_from_robots(self, base):
        self.allowed(base + "/")
        rp = self.robots.get(base)
        return list(rp.site_maps() or []) if rp else []

    def get(self, url, check_robots=True, timeout=20, headers=None):
        """Geeft (status, eind-url, inhoud, headers). 304 = niet gewijzigd."""
        if self.stop and self.stop.is_set():
            raise WebError("gestopt")
        if check_robots and not self.allowed(url):
            raise WebError(tr("niet toegestaan door robots.txt"))
        self._wait(urllib.parse.urlsplit(url).netloc)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip",
                                                   "Accept": "text/html,text/markdown,text/plain,*/*;q=0.5",
                                                   **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(MAX_BYTES + 1)
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return r.status, r.geturl(), body[:MAX_BYTES], r.headers
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return 304, url, b"", e.headers
            return e.code, url, b"", e.headers
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise WebError(f"{url}: {getattr(e, 'reason', e)}")


# =====================================================================
# HTML lezen: links en hoofdtekst
# =====================================================================

try:
    import lxml  # noqa: F401  - snellere HTML-parser als die er is
    PARSER = "lxml"
except ImportError:
    PARSER = "html.parser"


def _soup(html):
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        raise WebError(tr("beautifulsoup4 ontbreekt (pip install beautifulsoup4, of: sudo docrag-setup)"))
    return BeautifulSoup(html, PARSER)


def page_links(soup, base_url):
    out = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "javascript:", "tel:", "#")):
            continue
        out.append((urllib.parse.urljoin(base_url, href), " ".join(a.get_text(" ").split())[:120]))
    return out


MAIN_SELECTORS = ["main", "article", "[role=main]", ".rst-content", ".theme-doc-markdown", ".md-content",
                  ".markdown-body", ".markdown", ".document", ".content", "#content", ".page-content",
                  ".post-content", ".docs-content", ".mw-parser-output", "#main-content", ".body"]
NOISE = ["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "button", "svg",
         ".sidebar", ".toc", ".breadcrumb", ".breadcrumbs", ".navbar", ".headerlink", ".edit-this-page",
         ".theme-edit-this-page", ".pagination-nav", ".md-sidebar", ".wy-nav-side", ".rst-footer-buttons",
         "#mw-navigation", ".printfooter", ".catlinks", ".mw-editsection", ".cookie", ".banner"]


def _parse_sel(sel):
    """'main' / '.klasse' / '#id' / '[role=main]' -> (soort, waarde)"""
    if sel.startswith("."):
        return "class", sel[1:]
    if sel.startswith("#"):
        return "id", sel[1:]
    if sel.startswith("[role="):
        return "role", sel[6:-1]
    return "tag", sel


MAIN_RULES = [_parse_sel(s) for s in MAIN_SELECTORS]
NOISE_TAGS = {v for k, v in map(_parse_sel, NOISE) if k == "tag"}
NOISE_CLASSES = {v for k, v in map(_parse_sel, NOISE) if k == "class"}
NOISE_IDS = {v for k, v in map(_parse_sel, NOISE) if k == "id"}
EDIT_LINK = re.compile(r"^\s*(edit (on|this|page)|bewerk|view source|improve this page|suggest (an )?edit)", re.I)


def _main_prio(el):
    """Voorrang van een element als hoofdinhoud (lager = beter), of None."""
    classes = el.get("class") or ()
    for i, (kind, val) in enumerate(MAIN_RULES):
        if ((kind == "tag" and el.name == val) or (kind == "class" and val in classes)
                or (kind == "id" and el.get("id") == val) or (kind == "role" and el.get("role") == val)):
            return i
    return None


def _is_noise(el):
    if el.name in NOISE_TAGS or el.get("id") in NOISE_IDS:
        return True
    classes = el.get("class")
    return bool(classes) and not NOISE_CLASSES.isdisjoint(classes)


def main_text(html, url="", with_links=False):
    """Haalt de hoofdtekst uit een HTML-pagina en zet die om naar eenvoudige Markdown.
    Met with_links=True komen ook de links van de hele pagina terug (één keer parsen).
    Eén doorloop over de boom in plaats van CSS-selectors: veel sneller."""
    soup = _soup(html)
    title = soup.title.get_text(" ").strip() if soup.title else ""
    links = page_links(soup, url) if with_links else None
    root, best = None, None
    for el in soup.find_all(True):
        prio = _main_prio(el)
        if prio is None or (best is not None and prio > best[0]):
            continue
        n = len(el.get_text(" ", strip=True))
        if n >= MIN_TEXT and (best is None or (prio, -n) < best):
            root, best = el, (prio, -n)
    root = root or soup.body or soup
    for el in root.find_all(True):
        if not el.decomposed and _is_noise(el):
            el.decompose()
    for a in root.find_all("a"):
        if not a.decomposed and EDIT_LINK.match(a.get_text(" ")):
            a.decompose()
    md = _to_md(root).strip()
    md = re.sub(r"\n{3,}", "\n\n", md)
    if title and not md.lstrip().startswith("#"):
        md = f"# {title}\n\n{md}"
    return (title, md, links) if with_links else (title, md)


def _to_md(el):
    from bs4 import NavigableString, Tag
    out = []

    def walk(node, in_pre=False):
        for ch in node.children:
            if isinstance(ch, NavigableString):
                t = str(ch)
                out.append(t if in_pre else re.sub(r"\s+", " ", t))
                continue
            if not isinstance(ch, Tag):
                continue
            name = ch.name
            if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                out.append("\n\n" + "#" * int(name[1]) + " " + " ".join(ch.get_text(" ").split()) + "\n\n")
            elif name == "pre":
                out.append("\n\n```\n" + ch.get_text().strip("\n") + "\n```\n\n")
            elif name == "code" and not in_pre:
                out.append("`" + ch.get_text() + "`")
            elif name in ("p", "div", "section", "dl", "blockquote", "table", "figure"):
                out.append("\n\n")
                walk(ch, in_pre)
                out.append("\n\n")
            elif name == "li":
                out.append("\n- ")
                walk(ch, in_pre)
            elif name in ("ul", "ol"):
                out.append("\n")
                walk(ch, in_pre)
                out.append("\n")
            elif name == "tr":
                out.append("\n| " + " | ".join(" ".join(c.get_text(" ").split()) for c in ch.find_all(["td", "th"])) + " |")
            elif name == "br":
                out.append("\n")
            elif name in ("dt",):
                out.append("\n\n**" + " ".join(ch.get_text(" ").split()) + "**\n")
            elif name == "img":
                continue
            else:
                walk(ch, in_pre)
    walk(el)
    text = "".join(out)
    return "\n".join(line.rstrip() for line in text.splitlines())


# =====================================================================
# URL-regels
# =====================================================================

def norm_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        return None
    query = p.query if ("title=" in p.query or "page=" in p.query) else ""
    path = re.sub(r"/index\.html?$", "/", p.path) or "/"
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), path, query, ""))


def default_prefix(url):
    """Map van de startpagina: https://site/docs/en/latest/intro.html -> https://site/docs/en/latest/"""
    p = urllib.parse.urlsplit(norm_url(url) or url)
    path = p.path if p.path.endswith("/") else p.path.rsplit("/", 1)[0] + "/"
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, "", ""))


def lang_of(path):
    for seg in path.lower().strip("/").split("/")[:3]:
        if seg in LANGS:
            return seg
    return None


def wanted(url, prefixes):
    if not url or not any(url.startswith(p) for p in prefixes):
        return False
    path = urllib.parse.urlsplit(url).path
    if SKIP_EXT.search(path) or SKIP_PATH.search(path) or "Special:" in url or "action=" in url:
        return False
    start_langs = {lang_of(urllib.parse.urlsplit(p).path) for p in prefixes}
    lang = lang_of(path)
    return lang is None or lang in start_langs


def file_for(url, root):
    """Bestandsnaam voor een pagina: host/pad.md"""
    p = urllib.parse.urlsplit(url)
    path = p.path
    if path.endswith("/") or not path:
        path += "index"
    path = re.sub(r"\.(html?|php|aspx?|md|markdown|txt)$", "", path)
    if p.query:
        path += "_" + re.sub(r"[^\w-]+", "_", p.query)[:60]
    segs = [re.sub(r"[^\w.-]+", "_", s)[:80] or "_" for s in path.strip("/").split("/")]
    return root / p.netloc.replace(":", "_") / Path(*segs).with_suffix(".md")


# =====================================================================
# Lijsten met pagina's: llms.txt en sitemap.xml
# =====================================================================

def parse_llms(text, base):
    urls = []
    for m in re.finditer(r"\[([^\]]*)\]\((\S+?)\)", text):
        u = urllib.parse.urljoin(base, m.group(2))
        if u.startswith(("http://", "https://")):
            urls.append((u, m.group(1)))
    return urls


def read_sitemap(fetcher, url, limit=5000, depth=0):
    urls = []
    try:
        status, _, body, _ = fetcher.get(url, timeout=20)
    except WebError:
        return urls
    if status != 200 or not body:
        return urls
    try:
        if url.endswith(".gz"):
            body = gzip.decompress(body)
        root = ET.fromstring(body)
    except (ET.ParseError, OSError):
        return urls
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    if root.tag.endswith("sitemapindex") and depth < 2:
        for loc in root.findall(".//s:sitemap/s:loc", ns):
            urls += read_sitemap(fetcher, loc.text.strip(), limit - len(urls), depth + 1)
            if len(urls) >= limit:
                break
    else:
        urls += [loc.text.strip() for loc in root.findall(".//s:url/s:loc", ns) if loc.text]
    return urls[:limit]


# =====================================================================
# Een website-bron ophalen
# =====================================================================

def crawl_site(src, out_dir, log=print, progress=None, stop=None):
    """Haalt een [[web]]-bron op naar out_dir. Alleen gewijzigde pagina's opnieuw (ETag).

    src: {name, start, prefixes, method ('llms'|'sitemap'|'crawl'), max_pages, llms_url}
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_file = out_dir / ".docrag-pages.json"
    try:
        known = json.loads(state_file.read_text())
    except (OSError, ValueError):
        known = {}
    start = norm_url(src["start"])
    prefixes = src.get("prefixes") or [default_prefix(start)]
    max_pages = int(src.get("max_pages", 2000))
    method = src.get("method", "crawl")
    f = Fetcher(stop)

    queue, seen = deque(), set()

    def add(u):
        u = norm_url(u)
        if u and u not in seen and (wanted(u, prefixes) or u == start):
            seen.add(u)
            queue.append(u)

    if method == "llms" and src.get("llms_url"):
        try:
            status, final, body, _ = f.get(src["llms_url"])
            if status == 200:
                for u, _ in parse_llms(body.decode("utf-8", "replace"), final):
                    add(u)
                log(tr("  llms.txt: {len_queue} pagina's", len_queue=len(queue)))
        except WebError as e:
            log(tr("  llms.txt niet gelezen: {e}", e=e))
    if method == "sitemap" or (method == "llms" and not queue):
        base = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(start))
        maps = src.get("sitemaps") or f.sitemaps_from_robots(base) or [base + "/sitemap.xml"]
        for sm in maps:
            for u in read_sitemap(f, sm):
                add(u)
        log(tr("  sitemap: {len_queue} pagina's binnen {join_prefixes}", len_queue=len(queue), join_prefixes=', '.join(prefixes)))
    add(start)
    follow_links = method == "crawl" or len(queue) < 5

    saved, new_known, failed, n = 0, {}, 0, 0
    while queue and saved < max_pages:
        if stop and stop.is_set():
            log(tr("  gestopt"))
            break
        url = queue.popleft()
        n += 1
        prev = known.get(url, {})
        hdr = {}
        if prev.get("etag"):
            hdr["If-None-Match"] = prev["etag"]
        if prev.get("modified"):
            hdr["If-Modified-Since"] = prev["modified"]
        try:
            status, final, body, headers = f.get(url, headers=hdr)
        except WebError as e:
            failed += 1
            if "robots" in str(e) and n < 3:
                log(f"  {url}: {e}")
            continue
        if status == 304 and prev.get("file") and (out_dir / prev["file"]).exists():
            new_known[url] = prev
            saved += 1
            if follow_links:
                for u in prev.get("links", []):
                    add(u)
        elif status == 200:
            final = norm_url(final) or url
            ctype = (headers.get("Content-Type") or "").lower()
            links = []
            if "html" in ctype or body.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
                title, md, raw_links = main_text(body, final, with_links=True)
                if follow_links:
                    links = [norm_url(u) for u, _ in raw_links]
                    links = [u for u in links if u and wanted(u, prefixes)]
            elif "markdown" in ctype or "text/plain" in ctype or final.endswith((".md", ".txt")):
                md = body.decode("utf-8", "replace")
            else:
                continue
            if len(md) >= MIN_TEXT:
                path = file_for(final, out_dir)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"Origineel: {final}\n\n{md}\n", "utf-8")
                new_known[url] = {"file": str(path.relative_to(out_dir)), "etag": headers.get("ETag"),
                                  "modified": headers.get("Last-Modified"), "links": links}
                saved += 1
            for u in links:
                add(u)
        else:
            failed += 1
        if progress:
            progress(saved, min(max_pages, max(len(queue) + saved, 1)))
        if saved and saved % 50 == 0:
            log(tr("  {saved} pagina's opgehaald ({len_queue} nog in de rij)", saved=saved, len_queue=len(queue)))

    complete = not queue and not (stop and stop.is_set())
    if complete:
        # Pagina's die niet meer bestaan opruimen
        keep = {v["file"] for v in new_known.values()}
        for url, v in known.items():
            if v.get("file") and v["file"] not in keep:
                (out_dir / v["file"]).unlink(missing_ok=True)
    else:
        for url, v in known.items():   # onvolledige ronde: oude pagina's bewaren
            new_known.setdefault(url, v)
    state_file.write_text(json.dumps(new_known))
    if saved >= max_pages and queue:
        log(tr("  maximum van {max_pages} pagina's bereikt (verhoog max_pages om meer op te halen)", max_pages=max_pages))
    log(tr("  klaar: {saved} pagina's bewaard, {failed} mislukt", saved=saved, failed=failed))
    return saved


# =====================================================================
# Documentatie zoeken vanaf een link
# =====================================================================

def _host(url):
    return urllib.parse.urlsplit(url).netloc.lower()


def _registered(host):
    """example.org uit docs.example.org (eenvoudig, zonder publieke-suffixlijst)."""
    host = host.split(":")[0]
    parts = host.split(".")
    if re.fullmatch(r"[\d.]+", host) or len(parts) < 2:
        return host
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def git_repo_of(url):
    """https://github.com/o/r/blob/main/docs/x.md -> ('https://github.com/o/r', 'docs/x.md')"""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower()
    if not any(host == h or host.endswith("." + h) for h in GIT_HOSTS):
        return None, None
    segs = [s for s in p.path.split("/") if s]
    if len(segs) < 2:
        return None, None
    owner, repo = segs[0], re.sub(r"\.git$", "", segs[1])
    if owner in ("orgs", "topics", "sponsors", "features", "about", "explore", "login", "users"):
        return None, None
    rest = segs[2:]
    if rest and rest[0] == "-":
        rest = rest[1:]
    path = None
    if len(rest) >= 3 and rest[0] in ("blob", "edit", "tree", "src", "raw"):
        path = "/".join(rest[2:])
    return f"https://{host}/{owner}/{repo}", path


def analyze_git(url, prefer_path=None, log=print, timeout=180):
    """Kijkt in een git-repo (zonder alles te downloaden) waar de documentatie staat."""
    tmp = Path(tempfile.mkdtemp(prefix="docrag-git-"))
    try:
        r = subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:none", "--no-checkout", "--quiet",
                            url, str(tmp / "r")], capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if r.returncode != 0:
            raise WebError(tr("git-repo niet bereikbaar: {r_stderr_strip_200}", r_stderr_strip_200=r.stderr.strip()[-200:]))
        files = subprocess.run(["git", "-C", str(tmp / "r"), "ls-tree", "-r", "--name-only", "HEAD"],
                               capture_output=True, text=True, timeout=60).stdout.splitlines()
    except subprocess.TimeoutExpired:
        raise WebError(tr("git-repo te groot of te traag"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    docs = [f for f in files if f.lower().endswith(DOC_EXTS)]
    counts = {}
    for d in DOC_DIRS:
        n = sum(1 for f in docs if f.startswith(d + "/"))
        if n:
            counts[d] = n
    if prefer_path:
        d = prefer_path.split("/")[0] if "/" in prefer_path else ""
        # map van het bewerkbare bestand, zo hoog mogelijk binnen een docs-map
        for cand in DOC_DIRS:
            if prefer_path.startswith(cand + "/"):
                d = cand
                break
        if d:
            counts[d] = sum(1 for f in docs if f.startswith(d + "/"))
    if counts:
        best = max(counts, key=lambda k: (k == (prefer_path or "").split("/")[0], counts[k]))
        return {"paths": [best], "files": counts[best], "total_docs": len(docs)}
    return {"paths": [], "files": len(docs), "total_docs": len(docs)}


def _score_link(url, text, home_host):
    u, t = url.lower(), text.lower()
    host = _host(url)
    s = 0
    if any(w == t or t.startswith(w + " ") or t.endswith(" " + w) or w == t.rstrip("s") for w in DOC_WORDS):
        s += 6
    elif any(w in t for w in DOC_WORDS):
        s += 3
    if re.search(r"/(docs?|documentation|manual|handbook|guide|wiki|help|reference|learn)(/|$)", u):
        s += 4
    if host.startswith(DOC_HOST_PREFIX):
        s += 5
    if any(host.endswith(h) for h in DOC_HOSTS):
        s += 4
    if any(b in t or f"/{b}" in u for b in BAD_WORDS):
        s -= 8
    if host != home_host and _registered(host) != _registered(home_host) and not any(host.endswith(h) for h in DOC_HOSTS):
        s -= 3
    return s


def _probe_site(f, url, log):
    """Bekijkt één mogelijke documentatiesite. Geeft een kandidaat of None."""
    try:
        status, final, body, headers = f.get(url, timeout=15)
    except WebError as e:
        return None
    if status != 200 or not body:
        return None
    ctype = (headers.get("Content-Type") or "").lower()
    if "html" not in ctype:
        return None
    final = norm_url(final)
    title, md, all_links = main_text(body, final, with_links=True)
    prefix = default_prefix(final)
    # prefix één niveau ruimer als de startpagina in een submap zit zonder zusterlinks
    links = [norm_url(u) for u, _ in all_links]
    inside = {u for u in links if u and wanted(u, [prefix])}
    base = f"{urllib.parse.urlsplit(final).scheme}://{_host(final)}"
    host_root = base + "/"
    if len(inside) < 3 and prefix != host_root:
        wider = default_prefix(prefix.rstrip("/"))
        if len({u for u in links if u and wanted(u, [wider])}) > len(inside):
            prefix = wider
            inside = {u for u in links if u and wanted(u, [prefix])}
    cand = {"kind": "web", "start": final, "prefixes": [prefix], "title": title, "method": "crawl",
            "pages": None, "samples": [], "warnings": [], "preview": md[:700], "text_len": len(md)}
    # Edit-on-git-links
    for u, t in all_links:
        repo, path = git_repo_of(u)
        if repo and path and path.lower().endswith(DOC_EXTS + (".txt",)):
            cand["edit_repo"], cand["edit_path"] = repo, path
            break
    # llms.txt
    for llms in (prefix + "llms.txt", host_root + "llms.txt"):
        try:
            st, lfinal, lbody, _ = f.get(llms, timeout=10)
        except WebError:
            continue
        if st == 200 and lbody and not lbody.lstrip().startswith(b"<"):
            items = [(u, t) for u, t in parse_llms(lbody.decode("utf-8", "replace"), lfinal)
                     if _registered(_host(u)) == _registered(_host(final))]
            if len(items) >= 5:
                cand.update(method="llms", llms_url=lfinal, pages=len(items),
                            samples=[t or u for u, t in items[:6]])
                hosts = {default_prefix(f"{urllib.parse.urlsplit(u).scheme}://{_host(u)}/") for u, _ in items}
                cand["prefixes"] = sorted(set(cand["prefixes"]) | hosts)
                break
    # sitemap
    if cand["method"] == "crawl":
        maps = f.sitemaps_from_robots(base) or [base + "/sitemap.xml"]
        urls = []
        for sm in maps[:3]:
            urls += read_sitemap(f, sm, limit=20000)
        inside_sm = [u for u in (norm_url(x) for x in urls) if u and wanted(u, cand["prefixes"])]
        if len(inside_sm) >= 5:
            cand.update(method="sitemap", pages=len(inside_sm), sitemaps=maps[:3],
                        samples=[urllib.parse.urlsplit(u).path for u in inside_sm[:6]])
    if cand["method"] == "crawl":
        cand["samples"] = [urllib.parse.urlsplit(u).path for u in list(inside)[:6]]
        cand["pages"] = None
        cand["links_on_start"] = len(inside)
    if len(md) < MIN_TEXT and len(inside) < 3 and cand["method"] == "crawl":
        cand["warnings"].append(tr("Deze pagina toont bijna geen tekst. Waarschijnlijk wordt de inhoud met "
                                "JavaScript geladen; kies dan liever de git-repo."))
    other_lang = lang_of(urllib.parse.urlsplit(final).path)
    if other_lang and other_lang not in ("en",):
        cand["warnings"].append(tr("Deze documentatie is in taal '{other_lang}'.", other_lang=other_lang))
    if re.search(r"/v?\d+(\.\d+)+/", final) and not re.search(r"/(latest|stable|current)/", final):
        cand["warnings"].append(tr("Dit lijkt een oude of vaste versie. Kies indien mogelijk 'latest' of 'stable'."))
    return cand


def discover(url, log=print, stop=None):
    """Zoekt documentatie vanaf een link. Geeft een gesorteerde lijst kandidaten."""
    url = url.strip()
    if not re.match(r"^https?://", url):
        url = "https://" + url
    f = Fetcher(stop, delay=0.3)
    cands, seen_sites, seen_repos = [], set(), set()

    def add_git(repo, prefer=None, reason=""):
        if repo in seen_repos:
            return
        seen_repos.add(repo)
        log(tr("Git-repo bekijken: {repo}", repo=repo))
        try:
            info = analyze_git(repo, prefer, log)
        except WebError as e:
            log(f"  {e}")
            return
        if info["files"] < 3:
            log(tr("  weinig documentatiebestanden gevonden"))
            return
        where = ", ".join(p + "/" for p in info["paths"]) or tr("hele repo")
        cands.append({"kind": "git", "url": repo + ".git" if not repo.endswith(".git") else repo,
                      "repo": repo, "paths": info["paths"], "pages": info["files"],
                      "title": f"{repo.split('://', 1)[1]} ({where})", "reason": reason,
                      "warnings": [], "samples": [], "score": 0})

    def add_site(site_url, score, reason):
        key = default_prefix(site_url)
        if key in seen_sites or (stop and stop.is_set()):
            return None
        seen_sites.add(key)
        log(tr("Bekijken: {site_url}", site_url=site_url))
        c = _probe_site(f, site_url, log)
        if not c:
            log(tr("  niet bruikbaar"))
            return None
        if c["prefixes"][0] in {x["prefixes"][0] for x in cands if x["kind"] == "web"}:
            return None
        c["score"], c["reason"] = score, reason
        how = {"llms": "llms.txt", "sitemap": "sitemap", "crawl": tr("links volgen")}[c["method"]]
        log(tr("  {c_pages_or} pagina's via {how}", c_pages_or=c['pages'] or '?', how=how))
        cands.append(c)
        return c

    # 1. Is het zelf een git-repo?
    repo, path = git_repo_of(url)
    if repo:
        add_git(repo, path, tr("link naar git-repo"))
        return _finish(cands)

    # 2. De opgegeven pagina zelf en de links erop
    try:
        status, final, body, headers = f.get(url, timeout=20)
    except WebError as e:
        raise WebError(tr("Kan {url} niet openen: {e}", url=url, e=e))
    if status != 200:
        raise WebError(tr("{url} gaf status {status}", url=url, status=status))
    final = norm_url(final)
    home_host = _host(final)
    looks_docs = _score_link(final, "", home_host) >= 4
    soup = _soup(body)
    scored = {}
    repos = []
    for u, t in page_links(soup, final):
        u = norm_url(u)
        if not u:
            continue
        r, p = git_repo_of(u)
        if r:
            repos.append((r, p))
            continue
        s = _score_link(u, t, home_host)
        if s >= 4:
            key = default_prefix(u)
            if s > scored.get(key, (0, ""))[0]:
                scored[key] = (s, u, t)
    first = add_site(final, 8 if looks_docs else 2, tr("opgegeven pagina"))

    # 3. Beste doc-links van de pagina
    for key, (s, u, t) in sorted(scored.items(), key=lambda kv: -kv[1][0])[:5]:
        add_site(u, s, tr("link '{t}' op de pagina", t=t) if t else tr("link op de pagina"))

    # 4. Vaste plekken proberen
    reg = _registered(home_host)
    scheme = urllib.parse.urlsplit(final).scheme
    if not re.fullmatch(r"[\d.:]+|localhost(:\d+)?", home_host):
        name = reg.split(".")[0]
        for probe in (f"https://docs.{reg}/", f"https://{reg}/docs/", f"https://www.{reg}/docs/",
                      f"https://wiki.{reg}/", f"https://{name}.readthedocs.io/en/latest/",
                      f"https://{reg}/documentation/", f"https://{reg}/manual/"):
            if len([c for c in cands if c["kind"] == "web"]) >= 6:
                break
            add_site(probe, 4, tr("vaste plek"))
    else:
        for path in ("/docs/", "/documentation/", "/manual/", "/wiki/"):
            add_site(f"{scheme}://{home_host}{path}", 3, tr("vaste plek"))

    # De opgegeven pagina zelf alleen houden als die op documentatie lijkt, of als er niets beters is.
    if first and not looks_docs and any(c is not first and c["kind"] == "web" for c in cands):
        cands.remove(first)

    # 5. Git-repo's: via edit-links of via de pagina
    for c in list(cands):
        if c.get("edit_repo"):
            add_git(c["edit_repo"], c.get("edit_path"), tr("bron van {host_c_start} ('edit this page')", host_c_start=_host(c['start'])))
    for r, p in repos[:2]:
        add_git(r, p, tr("git-repo gelinkt op de pagina"))
    return _finish(cands)


def _finish(cands):
    for c in cands:
        s = c.get("score", 0)
        if c["kind"] == "web":
            s += {"llms": 4, "sitemap": 2, "crawl": 0}[c["method"]]
            s += min((c["pages"] or c.get("links_on_start", 0)) / 20, 4)
            s -= 6 * len([w for w in c["warnings"] if "JavaScript" in w])
            s -= 2 * len([w for w in c["warnings"] if "versie" in w or "taal" in w])
        else:
            s = 5 + min(c["pages"] / 20, 4)
            if "edit" in c.get("reason", ""):
                s += 3
        c["score"] = round(s, 1)
    cands.sort(key=lambda c: -c["score"])
    if cands:
        cands[0]["recommended"] = True
    return cands


def suggest_name(cand):
    if cand["kind"] == "git":
        parts = cand["repo"].rstrip("/").split("/")
        base = parts[-1]
        if base.lower() in ("docs", "doc", "documentation", "website", "site", "handbook", "manual", "wiki",
                            "user-guide", "guide", "book", "www"):
            base = parts[-2]
    else:
        host = _host(cand["start"])
        reg = _registered(host)
        base = reg.split(".")[0] if not re.fullmatch(r"[\d.:]+|localhost(:\d+)?", host) else host.replace(":", "-")
    name = re.sub(r"[^\w-]+", "-", base.lower()).strip("-")
    return name if name.endswith(("docs", "doc", "documentation")) else f"{name}-docs"
