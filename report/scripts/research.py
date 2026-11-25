#!/usr/bin/env python3
"""Small, dependency-free CLI for the scientific-research data contract."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "bibliography"))
from validate import ValidationError, normalize_doi, validate_metadata  # noqa: E402


STOPWORDS = {
    "about", "after", "also", "among", "based", "been", "before", "between", "from", "into",
    "more", "most", "other", "over", "paper", "results", "show", "study", "than", "that", "their",
    "these", "this", "through", "using", "with", "were", "which", "while", "предложен", "работа",
    "результаты", "статья", "также", "этого", "который", "использование", "метод", "исследование",
}


def safe_key(value):
    value = re.sub(r"[^a-z0-9]+", "", value.lower())
    if not value:
        raise ValueError("could not derive a safe key")
    return value[:80]


def request_json(url, attempts=3, cache_dir=None, cache_ttl=86400, payload=None):
    cache_path = None
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8") if payload is not None else None
    if cache_dir:
        cache_key = url.encode("utf-8") + (b"\0" + encoded if encoded is not None else b"")
        cache_path = Path(cache_dir) / (hashlib.sha256(cache_key).hexdigest() + ".json")
        if cache_path.is_file() and time.time() - cache_path.stat().st_mtime <= cache_ttl:
            return json.loads(cache_path.read_text(encoding="utf-8"))
    headers = {"User-Agent": "bmstu-report-system/1.0 (research import)"}
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=encoded, headers=headers)
    last = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                data = json.load(response)
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_text(cache_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            return data
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(2**attempt)
    raise RuntimeError(f"API request failed: {last}")


def atomic_text(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def log_event(papers, event):
    log = Path(papers).parent / "search-log.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")


def openalex_search(query, limit=10, cache_dir=None, language=None):
    parameters = {"search": query, "per-page": min(limit, 25)}
    if language:
        parameters["filter"] = f"language:{language}"
    params = urllib.parse.urlencode(parameters)
    return request_json("https://api.openalex.org/works?" + params, cache_dir=cache_dir).get("results", [])


def openalex_by_doi(doi):
    url = "https://api.openalex.org/works/https://doi.org/" + urllib.parse.quote(normalize_doi(doi), safe="")
    return request_json(url)


def crossref_search(query, limit=10, cache_dir=None):
    params = urllib.parse.urlencode({"query.bibliographic": query, "rows": min(limit, 25), "select": "DOI,title,author,published,container-title,type,URL"})
    return request_json("https://api.crossref.org/works?" + params, cache_dir=cache_dir).get("message", {}).get("items", [])


def semantic_scholar_search(query, limit=10, cache_dir=None):
    params = urllib.parse.urlencode({"query": query, "limit": min(limit, 20), "fields": "title,year,authors,externalIds,url,openAccessPdf,venue"})
    return request_json("https://api.semanticscholar.org/graph/v1/paper/search?" + params, cache_dir=cache_dir).get("data", [])


def cyberleninka_search(query, limit=10, cache_dir=None):
    """Search the public CyberLeninka endpoint and normalize known envelopes."""
    response = request_json("https://cyberleninka.ru/api/search", attempts=2, cache_dir=cache_dir,
                            payload={"mode": "articles", "q": query, "size": min(limit, 25), "from": 0})
    if isinstance(response, list):
        records = response
    else:
        records = next((response.get(name) for name in ("articles", "results", "items", "data")
                        if isinstance(response.get(name), list)), [])
    results = []
    for record in records[:limit]:
        title = _plain_markup(record.get("title") or record.get("name"))
        path = record.get("url") or record.get("link") or record.get("path") or record.get("slug") or record.get("id")
        if not title or not path:
            continue
        path = str(path)
        if not path.startswith(("http://", "https://")):
            path = path if path.startswith("/") else "/article/n/" + path
            path = "https://cyberleninka.ru" + path
        year = record.get("year") or record.get("publication_year") or record.get("published")
        match = re.search(r"(?:19|20)\d{2}", str(year or ""))
        results.append({"title": title, "year": int(match.group()) if match else None,
                        "doi": record.get("doi"), "id": path, "url": path})
    return results


def request_xml(url, attempts=3):
    request = urllib.request.Request(url, headers={"User-Agent": "bmstu-report-system/1.0 (research search)"})
    last = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return ET.fromstring(response.read())
        except (OSError, urllib.error.URLError, ET.ParseError) as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(2**attempt)
    raise RuntimeError(f"arXiv API request failed: {last}")


def request_bytes(url, attempts=3, max_bytes=20 * 1024 * 1024):
    request = urllib.request.Request(url, headers={"User-Agent": "bmstu-report-system/1.0 (open-access text)"})
    last = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                data = response.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise RuntimeError(f"response exceeds {max_bytes} bytes")
                return data, response.headers.get_content_type()
        except (OSError, urllib.error.URLError, RuntimeError) as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(2**attempt)
    raise RuntimeError(f"content request failed: {last}")


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _clean_text(value):
    return re.sub(r"\s+", " ", value or "").strip()


def _plain_markup(value):
    if not value:
        return ""
    try:
        root = ET.fromstring("<root>" + value + "</root>")
        return _clean_text("".join(root.itertext()))
    except ET.ParseError:
        return _clean_text(re.sub(r"<[^>]+>", " ", value))


def _brief(text, limit=800):
    text = _clean_text(text)
    if len(text) <= limit:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text)
    selected = ""
    for sentence in sentences:
        if selected and len(selected) + len(sentence) + 1 > limit:
            break
        selected = (selected + " " + sentence).strip()
    return selected or text[:limit].rsplit(" ", 1)[0] + "…"


def derive_keywords(metadata, text="", limit=12):
    explicit = metadata.get("keywords") or metadata.get("subjects") or []
    if isinstance(explicit, str):
        explicit = re.split(r"[,;]", explicit)
    result = []
    for keyword in explicit:
        cleaned = _clean_text(str(keyword)).casefold()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    corpus = " ".join([metadata.get("title", ""), metadata.get("abstract", ""), text[:5000]]).casefold()
    counts = {}
    for token in re.findall(r"[a-zа-яё][a-zа-яё0-9-]{3,}", corpus, re.I):
        if token not in STOPWORDS and not token.isdigit():
            counts[token] = counts.get(token, 0) + 1
    for token, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        if token not in result:
            result.append(token)
        if len(result) >= limit:
            break
    return result[:limit]


def source_text_for_summary(folder, metadata):
    abstract = _plain_markup(metadata.get("abstract", ""))
    if abstract:
        return abstract, "metadata abstract"
    for filename, origin in (("webtext.txt", "open web full text"), ("fulltext.txt", "extracted PDF text")):
        path = folder / filename
        if path.is_file():
            paragraphs = [line.strip("#= ") for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                          if len(line.strip("#= ")) >= 80]
            if paragraphs:
                return " ".join(paragraphs[:3]), origin
    return f"Источник «{metadata['title']}», {metadata.get('year') or 'год не указан'}, {metadata.get('venue') or metadata['type']}.", "bibliographic metadata"


def ensure_summary(folder, metadata):
    path = folder / "summary.md"
    if path.exists() and "<!-- auto-generated -->" not in path.read_text(encoding="utf-8", errors="replace"):
        return False
    source, origin = source_text_for_summary(folder, metadata)
    brief = _brief(source)
    keywords = derive_keywords(metadata, source)
    content = (
        f"<!-- auto-generated -->\n# {metadata['title']}\n\n"
        f"## Краткое содержание\n\n{brief}\n\n"
        f"## Ключевые слова\n\n{', '.join(keywords) if keywords else 'не определены'}\n\n"
        f"## Происхождение\n\nАвтоматически составлено из: {origin}. Требует проверки по первоисточнику.\n"
    )
    atomic_text(path, content)
    return True


def _summary_fields(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    summary_match = re.search(r"## Краткое содержание\s+(.*?)(?=\n## |\Z)", text, re.S | re.I)
    keyword_match = re.search(r"## Ключевые слова\s+(.*?)(?=\n## |\Z)", text, re.S | re.I)
    summary = _clean_text(summary_match.group(1)) if summary_match else _brief(text)
    keywords = [_clean_text(item).casefold() for item in re.split(r"[,;\n]", keyword_match.group(1)) if _clean_text(item)] if keyword_match else []
    return summary, keywords


def build_research_index(papers):
    papers = Path(papers)
    records = []
    for metadata_path in sorted(papers.glob("*/metadata.json")):
        metadata = validate_metadata(json.loads(metadata_path.read_text(encoding="utf-8")), metadata_path)
        ensure_summary(metadata_path.parent, metadata)
        summary, keywords = _summary_fields(metadata_path.parent / "summary.md")
        records.append({
            "key": metadata["key"], "title": metadata["title"], "year": metadata.get("year"),
            "authors": metadata.get("authors", []), "doi": metadata.get("doi"), "url": metadata.get("url"),
            "summary": summary, "keywords": keywords or derive_keywords(metadata, summary),
            "verification": metadata.get("verification", "pending"),
        })
    root = papers.parent
    atomic_text(root / "index.json", json.dumps({"schema_version": 1, "sources": records}, ensure_ascii=False, indent=2) + "\n")
    catalog = ["# Каталог найденных научных источников", "", "Перед внешним поиском проверьте эти источники.", ""]
    for record in records:
        catalog.extend([
            f"## {record['key']}: {record['title']}", "",
            f"Ключевые слова: {', '.join(record['keywords']) or 'не определены'}", "",
            record["summary"], "",
        ])
    atomic_text(root / "catalog.md", "\n".join(catalog).rstrip() + "\n")
    return records


def local_search(papers, query, limit=10):
    records = build_research_index(papers)
    terms = set(re.findall(r"[a-zа-яё0-9-]{3,}", query.casefold(), re.I))
    ranked = []
    for record in records:
        title = record["title"].casefold()
        keywords = " ".join(record["keywords"]).casefold()
        summary = record["summary"].casefold()
        score = sum(5 for term in terms if term in title) + sum(3 for term in terms if term in keywords) + sum(1 for term in terms if term in summary)
        if score:
            ranked.append((score, record))
    return [record for _, record in sorted(ranked, key=lambda item: (-item[0], item[1]["key"]))[:limit]]


class ArticleHTMLParser(HTMLParser):
    """Conservative block extractor for official article HTML."""

    BLOCKS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "figcaption", "caption", "li", "blockquote"}
    IGNORED = {"script", "style", "noscript", "svg", "nav", "header", "footer"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.article_depth = 0
        self.ignore_depth = 0
        self.block = None
        self.buffer = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "article" or "ltx_document" in attributes.get("class", "").split():
            self.article_depth += 1
        if self.article_depth and tag in self.IGNORED:
            self.ignore_depth += 1
        if self.article_depth and not self.ignore_depth and tag in self.BLOCKS and self.block is None:
            self.block, self.buffer = tag, []

    def handle_endtag(self, tag):
        if self.block == tag:
            text = _clean_text("".join(self.buffer))
            if text:
                prefix = "#" * int(tag[1]) + " " if re.fullmatch(r"h[1-6]", tag) else ""
                self.blocks.append(prefix + text)
            self.block, self.buffer = None, []
        if self.article_depth and tag in self.IGNORED and self.ignore_depth:
            self.ignore_depth -= 1
        if tag == "article" and self.article_depth:
            self.article_depth -= 1

    def handle_data(self, data):
        if self.block and not self.ignore_depth:
            self.buffer.append(data)


def parse_article_html(data):
    parser = ArticleHTMLParser()
    parser.feed(data.decode("utf-8", errors="replace"))
    if not parser.blocks:
        raise RuntimeError("HTML page has no recognized article body")
    return "\n\n".join(parser.blocks) + "\n"


class CyberLeninkaHTMLParser(HTMLParser):
    """Extract only the article body explicitly marked by CyberLeninka."""

    BLOCKS = {"h1", "h2", "h3", "h4", "p", "li", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.body_depth = 0
        self.block = None
        self.buffer = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())
        if self.body_depth:
            self.body_depth += 1
        elif attributes.get("itemprop") == "articleBody" or classes.intersection({"ocr", "article-content"}):
            self.body_depth = 1
        if self.body_depth and tag in self.BLOCKS and self.block is None:
            self.block, self.buffer = tag, []

    def handle_endtag(self, tag):
        if self.body_depth and tag == self.block:
            content = _clean_text(" ".join(self.buffer))
            if content:
                prefix = "#" * int(tag[1]) + " " if re.fullmatch(r"h[1-4]", tag) else ""
                self.blocks.append(prefix + content)
            self.block, self.buffer = None, []
        if self.body_depth:
            self.body_depth -= 1

    def handle_data(self, data):
        if self.body_depth and self.block:
            self.buffer.append(data)


def parse_cyberleninka_html(data):
    parser = CyberLeninkaHTMLParser()
    parser.feed(data.decode("utf-8", errors="replace"))
    text = "\n\n".join(parser.blocks).strip()
    if len(text) < 200:
        raise RuntimeError("CyberLeninka page contains no marked article body")
    return text + "\n"


def parse_jats_xml(data):
    root = ET.fromstring(data)
    body = next((node for node in root.iter() if _local_name(node.tag) == "body"), None)
    if body is None:
        raise RuntimeError("JATS XML has no article body")
    blocks = []

    def visit(node):
        name = _local_name(node.tag)
        if name in {"title", "p", "caption"}:
            text = _clean_text("".join(node.itertext()))
            if text:
                blocks.append(("## " if name == "title" else "") + text)
            return
        for child in node:
            visit(child)

    visit(body)
    if not blocks:
        raise RuntimeError("JATS XML article body is empty")
    return "\n\n".join(blocks) + "\n"


def parse_bioc_json(data):
    documents = json.loads(data.decode("utf-8"))
    blocks = []
    for collection in documents if isinstance(documents, list) else [documents]:
        for document in collection.get("documents", [collection]) if isinstance(collection, dict) else []:
            for passage in document.get("passages", []):
                text = _clean_text(passage.get("text"))
                if text:
                    section = _clean_text((passage.get("infons") or {}).get("section_type") or (passage.get("infons") or {}).get("type"))
                    blocks.append((f"## {section}\n" if section else "") + text)
    if not blocks:
        raise RuntimeError("BioC response contains no text passages")
    return "\n\n".join(blocks) + "\n"


def arxiv_search(query, limit=10):
    params = urllib.parse.urlencode({"search_query": "all:" + query, "start": 0, "max_results": min(limit, 25)})
    root = request_xml("https://export.arxiv.org/api/query?" + params)
    atom = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    results = []
    for entry in root.findall("a:entry", atom):
        identifier = (entry.findtext("a:id", "", atom).rsplit("/", 1)[-1])
        results.append({
            "id": identifier, "title": " ".join(entry.findtext("a:title", "", atom).split()),
            "year": (entry.findtext("a:published", "", atom) or "")[:4] or None,
            "doi": entry.findtext("arxiv:doi", None, atom),
            "authors": [node.findtext("a:name", "", atom) for node in entry.findall("a:author", atom)],
            "pdf_url": "https://arxiv.org/pdf/" + identifier,
        })
    return results


def arxiv_by_id(identifier):
    identifier = identifier.strip()
    if not re.fullmatch(r"(?:[a-z-]+(?:\.[A-Z]{2})?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?", identifier, re.I):
        raise ValueError("invalid arXiv identifier")
    params = urllib.parse.urlencode({"id_list": identifier, "max_results": 1})
    root = request_xml("https://export.arxiv.org/api/query?" + params)
    atom = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    entry = root.find("a:entry", atom)
    if entry is None:
        raise RuntimeError(f"arXiv record not found: {identifier}")
    names = [node.findtext("a:name", "", atom).strip() for node in entry.findall("a:author", atom)]
    authors = []
    for name in names:
        parts = name.split()
        authors.append({"family": parts[-1] if parts else name, "given": " ".join(parts[:-1])})
    published = entry.findtext("a:published", "", atom)
    canonical = entry.findtext("a:id", "", atom).rsplit("/", 1)[-1]
    categories = [node.attrib.get("term") for node in entry.findall("a:category", atom) if node.attrib.get("term")]
    return {
        "metadata": {
            "schema_version": 1, "key": safe_key((authors[0]["family"] if authors else "arxiv") + (published[:4] or "") + canonical),
            "type": "preprint", "title": " ".join(entry.findtext("a:title", "", atom).split()),
            "authors": authors, "year": int(published[:4]) if published[:4].isdigit() else None,
            "venue": "arXiv", "pages": None, "doi": entry.findtext("arxiv:doi", None, atom),
            "url": "https://arxiv.org/abs/" + canonical, "accessed_at": None,
            "verification": "pending", "overrides": {},
            "abstract": _clean_text(entry.findtext("a:summary", "", atom)), "keywords": categories,
        },
        "pdf_url": "https://arxiv.org/pdf/" + canonical,
    }


def download_open_pdf(url, target, timeout=120):
    request = urllib.request.Request(url, headers={"User-Agent": "bmstu-report-system/1.0 (open-access PDF)"})
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="paper.pdf.", dir=target.parent)
    try:
        total = 0
        first = b""
        deadline = time.monotonic() + timeout
        with os.fdopen(fd, "wb") as stream, urllib.request.urlopen(request, timeout=10) as response:
            content_type = response.headers.get_content_type()
            while True:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"open-access PDF download exceeded {timeout} seconds")
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                if not first:
                    first = chunk
                total += len(chunk)
                if total > 50 * 1024 * 1024:
                    raise RuntimeError("open-access PDF exceeds 50 MiB")
                stream.write(chunk)
        if not first or (content_type != "application/pdf" and not first.startswith(b"%PDF")):
            raise RuntimeError("open-access URL did not return a PDF")
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def oa_candidates(doi, email=None):
    """Return legal OA PDF candidates with provenance, without guessing URLs."""
    candidates = []
    work = openalex_by_doi(doi)
    locations = [work.get("best_oa_location")] + list(work.get("locations") or [])
    for location in locations:
        if location and location.get("is_oa") and location.get("pdf_url"):
            candidates.append(("openalex", location["pdf_url"]))
    if email:
        url = "https://api.unpaywall.org/v2/" + urllib.parse.quote(normalize_doi(doi), safe="") + "?" + urllib.parse.urlencode({"email": email})
        record = request_json(url)
        best = record.get("best_oa_location") or {}
        if best.get("url_for_pdf"):
            candidates.append(("unpaywall", best["url_for_pdf"]))
    # Crossref links are used only when the publisher explicitly labels them PDF.
    crossref = request_json("https://api.crossref.org/works/" + urllib.parse.quote(normalize_doi(doi), safe=""))["message"]
    for link in crossref.get("link") or []:
        if link.get("URL") and link.get("content-type") == "application/pdf":
            candidates.append(("crossref", link["URL"]))
    seen, unique = set(), []
    for provider, url in candidates:
        if url not in seen:
            seen.add(url)
            unique.append((provider, url))
    return unique


def fetch_pdf(doi, target, papers, email=None, timeout=120):
    attempts = []
    for provider, url in oa_candidates(doi, email):
        try:
            download_open_pdf(url, target, timeout)
            log_event(papers, {"action": "fetch", "doi": normalize_doi(doi), "provider": provider, "url": url, "status": "ok"})
            return provider, url
        except Exception as exc:
            attempts.append(f"{provider}: {exc}")
            log_event(papers, {"action": "fetch", "doi": normalize_doi(doi), "provider": provider, "url": url, "status": "error", "error": str(exc)})
    if not attempts:
        raise RuntimeError("no legal open-access PDF location found")
    raise RuntimeError("all open-access PDF locations failed: " + "; ".join(attempts))


def _run_checked(command, label):
    completed = subprocess.run(command, capture_output=True, check=False)
    if completed.returncode:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{label} failed: {message}")
    return completed.stdout.decode("utf-8", errors="replace")


def _pdf_page_count(pdf_path):
    executable = shutil.which("pdfinfo")
    if not executable:
        raise RuntimeError("pdfinfo is required for page-wise extraction")
    text = _run_checked([executable, str(pdf_path)], "pdfinfo")
    match = re.search(r"(?m)^Pages:\s+(\d+)\s*$", text)
    if not match:
        raise RuntimeError("pdfinfo did not report a page count")
    return int(match.group(1))


def _extract_with_pdftotext(pdf_path, method):
    executable = shutil.which("pdftotext")
    if not executable:
        raise RuntimeError("pdftotext is not installed")
    option = {"layout": "-layout", "raw": "-raw", "reading": None}[method]
    command = [executable]
    if option:
        command.append(option)
    command.extend([str(pdf_path), "-"])
    text = _run_checked(command, f"pdftotext ({method})")
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def _extract_with_ghostscript(pdf_path):
    executable = shutil.which("gs")
    if not executable:
        raise RuntimeError("Ghostscript is not installed")
    pages = []
    for number in range(1, _pdf_page_count(pdf_path) + 1):
        pages.append(_run_checked([
            executable, "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=txtwrite",
            f"-dFirstPage={number}", f"-dLastPage={number}", "-sOutputFile=-", str(pdf_path),
        ], f"Ghostscript page {number}"))
    return pages


def _extract_with_ocr(pdf_path, language):
    renderer, tesseract = shutil.which("pdftoppm"), shutil.which("tesseract")
    if not renderer or not tesseract:
        raise RuntimeError("OCR requires both pdftoppm and tesseract")
    pages = []
    with tempfile.TemporaryDirectory(prefix="research-ocr-") as directory:
        for number in range(1, _pdf_page_count(pdf_path) + 1):
            prefix = str(Path(directory) / "page")
            _run_checked([renderer, "-f", str(number), "-l", str(number), "-r", "300", "-singlefile", "-png", str(pdf_path), prefix], f"render PDF page {number}")
            pages.append(_run_checked([tesseract, prefix + ".png", "stdout", "-l", language], f"OCR page {number}"))
    return pages


def _text_quality(pages):
    text = "\n".join(pages)
    visible = sum(not character.isspace() for character in text)
    replacements = text.count("\ufffd")
    long_spaces = sum(len(match.group(0)) - 2 for match in re.finditer(r" {3,}", text))
    # Line-ending hyphens are a useful proxy for broken reading flow. Layout
    # whitespace is penalized separately, while legitimate in-word hyphens remain.
    broken_lines = sum(line.rstrip().endswith("-") for line in text.splitlines())
    score = visible - replacements * 100 - long_spaces * 0.25 - broken_lines * 5
    warning = None
    if visible < max(50, len(pages) * 10) or replacements / max(1, len(text)) > 0.02:
        warning = "sparse or garbled extraction; OCR/visual review required"
    return score, visible, warning


def extract_fulltext(pdf_path, output_path, method="auto", ocr_language="eng+rus"):
    """Extract page-delimited, explicitly unverified text using selectable fallbacks."""
    extractors = {
        "reading": lambda: _extract_with_pdftotext(pdf_path, "reading"),
        "layout": lambda: _extract_with_pdftotext(pdf_path, "layout"),
        "raw": lambda: _extract_with_pdftotext(pdf_path, "raw"),
        "ghostscript": lambda: _extract_with_ghostscript(pdf_path),
        "ocr": lambda: _extract_with_ocr(pdf_path, ocr_language),
    }
    requested = ("reading", "layout", "raw", "ghostscript") if method == "auto" else (method,)
    candidates, errors = [], {}
    for name in requested:
        try:
            pages = extractors[name]()
            score, visible, warning = _text_quality(pages)
            candidates.append((score, name, pages, visible, warning))
        except Exception as exc:
            errors[name] = str(exc)
    if not candidates and method == "auto":
        try:
            pages = extractors["ocr"]()
            score, visible, warning = _text_quality(pages)
            candidates.append((score, "ocr", pages, visible, warning))
        except Exception as exc:
            errors["ocr"] = str(exc)
    if not candidates:
        raise RuntimeError("all text extraction methods failed: " + "; ".join(f"{key}: {value}" for key, value in errors.items()))
    score, selected, pages, visible, warning = max(candidates, key=lambda item: item[0])
    content = "".join(f"===== PDF PAGE {number} =====\n{page.rstrip()}\n\n" for number, page in enumerate(pages, 1))
    atomic_text(output_path, content)
    metadata = {
        "schema_version": 1, "method": selected, "pages": len(pages), "visible_characters": visible,
        "quality_score": round(score, 2), "warning": warning, "verified": False,
        "candidates": [{"method": name, "score": round(candidate_score, 2)} for candidate_score, name, *_ in candidates],
        "errors": errors,
    }
    atomic_text(Path(output_path).with_name("fulltext.metadata.json"), json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    if warning:
        print(f"warning: {output_path}: {warning}", file=sys.stderr)
    return len(pages)


def crossref_metadata(doi):
    doi = normalize_doi(doi)
    data = request_json("https://api.crossref.org/works/" + urllib.parse.quote(doi, safe=""))["message"]
    published = data.get("published-print") or data.get("published-online") or {}
    parts = published.get("date-parts") or []
    year = parts[0][0] if parts and parts[0] else None
    kind = "journal" if data.get("type") == "journal-article" else "conference"
    raw_authors = data.get("author", [])
    authors = []
    for author in raw_authors:
        family = author.get("family") or author.get("name") or author.get("literal")
        if family:
            authors.append({"family": family, "given": author.get("given", "")})
    first_author = authors[0]["family"] if authors else "source"
    return {
        "schema_version": 1,
        "key": safe_key(first_author + str(year or "") + (data.get("title") or ["work"])[0].split()[0]),
        "type": kind,
        "title": (data.get("title") or [""])[0],
        "authors": authors,
        "year": year,
        "venue": (data.get("container-title") or [""])[0] or None,
        "pages": data.get("page"),
        "doi": doi,
        "url": data.get("URL"),
        "accessed_at": None,
        "verification": "pending",
        "overrides": {},
        "abstract": _plain_markup(data.get("abstract", "")),
        "keywords": data.get("subject") or [],
    }


def add_source(args):
    if args.download_pdf and not (args.doi or args.arxiv):
        raise ValueError("automatic PDF discovery is available only for DOI or arXiv imports")
    arxiv_pdf = None
    if args.doi:
        metadata = crossref_metadata(args.doi)
    elif args.arxiv:
        record = arxiv_by_id(args.arxiv)
        metadata, arxiv_pdf = record["metadata"], record["pdf_url"]
    else:
        if not args.title or not args.key:
            raise ValueError("--url import requires --key and --title (metadata is not guessed from a page)")
        metadata = {
            "schema_version": 1, "key": args.key, "type": "online", "title": args.title,
            "authors": [], "year": None, "venue": None, "pages": None, "doi": None,
            "url": args.url, "accessed_at": date.today().isoformat(), "verification": "pending", "overrides": {},
        }
    if args.key:
        metadata["key"] = args.key
    metadata = validate_metadata(metadata)
    target = Path(args.papers) / metadata["key"]
    target.mkdir(parents=True, exist_ok=True)
    path = target / "metadata.json"
    if path.exists() and not args.force:
        raise FileExistsError(f"{path} exists; use --force (overrides are preserved)")
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        metadata["overrides"] = old.get("overrides", {})
    path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ensure_summary(target, metadata)
    build_research_index(args.papers)
    event = {"action": "add", "key": metadata["key"], "doi": metadata["doi"], "url": metadata["url"]}
    if args.download_pdf:
        try:
            if arxiv_pdf:
                download_open_pdf(arxiv_pdf, target / "paper.pdf", args.download_timeout)
                provider, pdf_url = "arxiv", arxiv_pdf
                log_event(args.papers, {"action": "fetch", "key": metadata["key"], "provider": provider, "url": pdf_url, "status": "ok"})
            else:
                provider, pdf_url = fetch_pdf(args.doi, target / "paper.pdf", args.papers, args.email, args.download_timeout)
            event.update(pdf=pdf_url, pdf_provider=provider)
            if args.fulltext:
                event["fulltext_pages"] = extract_fulltext(target / "paper.pdf", target / "fulltext.txt", args.extract_method, args.ocr_language)
        except Exception as exc:
            event["pdf"] = "error"
            event["pdf_error"] = str(exc)
            log_event(args.papers, event)
            raise
    log_event(args.papers, event)
    print(path)


def _search_rows(provider, query, limit, cache_dir):
    if provider in {"openalex", "openalex-ru"}:
        for work in openalex_search(query, limit, cache_dir, "ru" if provider == "openalex-ru" else None):
            yield {"provider": provider, "title": work.get("display_name", ""), "year": work.get("publication_year"), "doi": work.get("doi"), "id": work.get("id")}
    elif provider == "cyberleninka":
        for work in cyberleninka_search(query, limit, cache_dir):
            yield {"provider": provider, **work}
    elif provider == "crossref":
        for work in crossref_search(query, limit, cache_dir):
            parts = (work.get("published") or {}).get("date-parts") or []
            yield {"provider": provider, "title": (work.get("title") or [""])[0], "year": parts[0][0] if parts and parts[0] else None, "doi": work.get("DOI"), "id": work.get("URL")}
    elif provider == "semantic-scholar":
        for work in semantic_scholar_search(query, limit, cache_dir):
            external = work.get("externalIds") or {}
            yield {"provider": provider, "title": work.get("title", ""), "year": work.get("year"), "doi": external.get("DOI"), "id": work.get("paperId"), "pdf_url": (work.get("openAccessPdf") or {}).get("url")}
    elif provider == "arxiv":
        for work in arxiv_search(query, limit):
            yield {"provider": provider, "title": work["title"], "year": work["year"], "doi": work["doi"], "id": work["id"], "pdf_url": work["pdf_url"]}


def search(args):
    russian = ["cyberleninka", "openalex-ru"]
    international = ["openalex", "crossref", "arxiv", "semantic-scholar"]
    if args.provider == "priority":
        providers = russian + ["openalex"]
    elif args.provider == "russian":
        providers = russian
    elif args.provider == "all":
        providers = russian + international
    else:
        providers = [args.provider]
    local = local_search(args.papers, args.query, args.limit)
    rows = [{
        "provider": "local", "title": record["title"], "year": record["year"],
        "doi": record["doi"], "id": record["key"], "summary": record["summary"],
        "keywords": record["keywords"],
    } for record in local]
    failures = []
    identities = {normalize_doi(row.get("doi")) or re.sub(r"\W+", "", row["title"].casefold()) for row in rows}
    if args.local_only:
        providers = []
    cache_dir = Path(args.papers).parent / ".cache"
    for provider in providers:
        try:
            found = list(_search_rows(provider, args.query, args.limit, cache_dir))
            log_event(args.papers, {"action": "search", "provider": provider, "query": args.query, "count": len(found), "status": "ok"})
            for row in found:
                identity = normalize_doi(row.get("doi")) or re.sub(r"\W+", "", row["title"].casefold())
                if identity not in identities:
                    identities.add(identity)
                    rows.append(row)
        except Exception as exc:
            failures.append(f"{provider}: {exc}")
            log_event(args.papers, {"action": "search", "provider": provider, "query": args.query, "status": "error", "error": str(exc)})
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            print(f"{row['provider']}\t{row.get('year') or '-'}\t{row.get('doi') or '-'}\t{row['title']}")
            if row["provider"] == "local":
                print(f"  key={row['id']} | keywords={', '.join(row.get('keywords') or [])}")
                print(f"  {row.get('summary', '')}")
            elif row.get("id") and str(row["id"]).startswith(("http://", "https://")):
                print(f"  url={row['id']}")
    if not rows and failures:
        raise RuntimeError("; ".join(failures))
    for failure in failures:
        print(f"warning: {failure}", file=sys.stderr)


def fetch(args):
    metadata_path = Path(args.papers) / args.key / "metadata.json"
    if not metadata_path.is_file():
        raise FileNotFoundError(metadata_path)
    metadata = validate_metadata(json.loads(metadata_path.read_text(encoding="utf-8")), metadata_path)
    target = metadata_path.parent
    arxiv_match = re.search(r"arxiv\.org/abs/([^?#]+)", metadata.get("url") or "", re.I)
    if metadata.get("doi"):
        provider, url = fetch_pdf(metadata["doi"], target / "paper.pdf", args.papers, args.email, args.download_timeout)
    elif arxiv_match:
        provider, url = "arxiv", "https://arxiv.org/pdf/" + arxiv_match.group(1)
        download_open_pdf(url, target / "paper.pdf", args.download_timeout)
        log_event(args.papers, {"action": "fetch", "key": args.key, "provider": provider, "url": url, "status": "ok"})
    else:
        raise ValueError(f"{args.key}: DOI or an arXiv URL is required for automatic OA discovery")
    pages = extract_fulltext(target / "paper.pdf", target / "fulltext.txt", args.extract_method, args.ocr_language) if args.fulltext else None
    print(f"{args.key}: PDF from {provider}: {url}")
    if pages is not None:
        print(f"{args.key}: extracted {pages} PDF pages to {target / 'fulltext.txt'}")


def extract(args):
    target = Path(args.papers) / args.key
    pdf = target / "paper.pdf"
    if not pdf.is_file():
        raise FileNotFoundError(pdf)
    pages = extract_fulltext(pdf, target / "fulltext.txt", args.method, args.ocr_language)
    extraction_metadata = json.loads((target / "fulltext.metadata.json").read_text(encoding="utf-8"))
    metadata = validate_metadata(json.loads((target / "metadata.json").read_text(encoding="utf-8")), target / "metadata.json")
    ensure_summary(target, metadata)
    build_research_index(args.papers)
    log_event(args.papers, {"action": "extract", "key": args.key, "pages": pages, "method": extraction_metadata["method"], "status": "ok"})
    print(f"{args.key}: extracted {pages} PDF pages")


def _resolve_europepmc(doi):
    query = urllib.parse.urlencode({"query": f'DOI:"{normalize_doi(doi)}"', "format": "json", "pageSize": 1})
    results = request_json("https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + query).get("resultList", {}).get("result", [])
    if not results:
        raise RuntimeError("Europe PMC has no record for this DOI")
    record = results[0]
    pmcid = record.get("pmcid")
    if not pmcid or str(record.get("isOpenAccess", "N")).upper() != "Y":
        raise RuntimeError("Europe PMC record is not in the reusable open-access full-text subset")
    return pmcid


def webtext_candidates(metadata):
    candidates = []
    source_url = metadata.get("url") or ""
    if re.search(r"https?://(?:www\.)?cyberleninka\.ru/article/", source_url, re.I):
        candidates.append(("cyberleninka-html", source_url, parse_cyberleninka_html))
    arxiv_match = re.search(r"arxiv\.org/abs/([^?#]+)", source_url, re.I)
    if arxiv_match:
        candidates.append(("arxiv-html", "https://arxiv.org/html/" + arxiv_match.group(1), parse_article_html))
    if metadata.get("doi"):
        try:
            pmcid = _resolve_europepmc(metadata["doi"])
            candidates.append(("europepmc-jats", f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML", parse_jats_xml))
            candidates.append(("pmc-bioc", f"https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode", parse_bioc_json))
        except Exception:
            # Resolution failure is recorded by webtext() if no other source works.
            pass
    return candidates


def webtext(args):
    metadata_path = Path(args.papers) / args.key / "metadata.json"
    if not metadata_path.is_file():
        raise FileNotFoundError(metadata_path)
    metadata = validate_metadata(json.loads(metadata_path.read_text(encoding="utf-8")), metadata_path)
    candidates = webtext_candidates(metadata)
    if args.provider != "auto":
        candidates = [candidate for candidate in candidates if candidate[0] == args.provider]
    if not candidates:
        raise RuntimeError(f"{args.key}: no supported open full-text web source found")
    errors = []
    for provider, url, parser in candidates:
        try:
            data, content_type = request_bytes(url)
            text = parser(data)
            if len(text) < 500:
                raise RuntimeError("parsed article text is unexpectedly short")
            target = metadata_path.parent
            atomic_text(target / "webtext.txt", text)
            details = {
                "schema_version": 1, "provider": provider, "source_url": url,
                "content_type": content_type, "characters": len(text), "verified": False,
                "page_mapping": None,
                "notice": "HTML/XML text has no reliable mapping to PDF or printed pages; verify claims against the source.",
            }
            atomic_text(target / "webtext.metadata.json", json.dumps(details, ensure_ascii=False, indent=2) + "\n")
            ensure_summary(target, metadata)
            build_research_index(args.papers)
            log_event(args.papers, {"action": "webtext", "key": args.key, "provider": provider, "url": url, "characters": len(text), "status": "ok"})
            print(f"{args.key}: parsed {len(text)} characters from {provider}: {url}")
            return
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
            log_event(args.papers, {"action": "webtext", "key": args.key, "provider": provider, "url": url, "status": "error", "error": str(exc)})
    raise RuntimeError("all web full-text sources failed: " + "; ".join(errors))


def check(papers):
    failed = 0
    for path in sorted(Path(papers).glob("*/metadata.json")):
        try:
            data = validate_metadata(json.loads(path.read_text(encoding="utf-8")), path)
            if path.parent.name != data["key"]:
                raise ValidationError(f"{path}: directory and key differ")
            pdf = path.parent / "paper.pdf"
            if pdf.exists() and not pdf.read_bytes()[:4] == b"%PDF":
                raise ValidationError(f"{pdf}: invalid PDF signature")
            fulltext = path.parent / "fulltext.txt"
            if fulltext.exists() and not re.search(r"(?m)^===== PDF PAGE 1 =====$", fulltext.read_text(encoding="utf-8", errors="replace")):
                raise ValidationError(f"{fulltext}: missing PDF page delimiters")
            extraction = path.parent / "fulltext.metadata.json"
            if extraction.exists():
                extraction_data = json.loads(extraction.read_text(encoding="utf-8"))
                allowed_methods = {"reading", "layout", "raw", "ghostscript", "ocr"}
                if extraction_data.get("method") not in allowed_methods or extraction_data.get("verified") is not False:
                    raise ValidationError(f"{extraction}: invalid extraction method or verified flag")
            webtext_path = path.parent / "webtext.txt"
            webtext_metadata = path.parent / "webtext.metadata.json"
            if webtext_path.exists() != webtext_metadata.exists():
                raise ValidationError(f"{path.parent}: webtext.txt and webtext.metadata.json must exist together")
            if webtext_metadata.exists():
                web_data = json.loads(webtext_metadata.read_text(encoding="utf-8"))
                if web_data.get("verified") is not False or web_data.get("page_mapping") is not None:
                    raise ValidationError(f"{webtext_metadata}: web text must remain unverified and unpaginated")
            evidence = path.parent / "evidence.json"
            if evidence.exists():
                claims = json.loads(evidence.read_text(encoding="utf-8"))
                if not isinstance(claims, list):
                    raise ValidationError(f"{evidence}: expected an array")
                allowed = {"verified", "partially_supported", "contradicted", "unverified"}
                for i, claim in enumerate(claims):
                    if claim.get("source_key") != data["key"] or claim.get("status") not in allowed:
                        raise ValidationError(f"{evidence}: invalid claim #{i + 1}")
            print(f"OK {data['key']}")
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            failed += 1
            print(f"ERROR {exc}", file=sys.stderr)
    return failed


def report(papers):
    records = build_research_index(papers)
    paths = sorted(Path(papers).glob("*/metadata.json"))
    statuses = {}
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        statuses[data.get("verification", "missing")] = statuses.get(data.get("verification", "missing"), 0) + 1
    print(f"sources: {len(paths)}")
    for key, count in sorted(statuses.items()):
        print(f"{key}: {count}")
    print(f"catalog: {Path(papers).parent / 'catalog.md'} ({len(records)} indexed)")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="research")
    parser.add_argument("--papers", default="research/papers")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    choice = add.add_mutually_exclusive_group(required=True)
    choice.add_argument("--doi")
    choice.add_argument("--arxiv")
    choice.add_argument("--url")
    add.add_argument("--key")
    add.add_argument("--title")
    add.add_argument("--force", action="store_true")
    add.add_argument("--download-pdf", action="store_true", help="try legal OA locations from OpenAlex, Unpaywall and Crossref")
    add.add_argument("--fulltext", action="store_true", help="extract page-delimited text after downloading PDF")
    add.add_argument("--email", default=os.environ.get("UNPAYWALL_EMAIL"), help="email required to query Unpaywall")
    add.add_argument("--download-timeout", type=int, default=120, help="total seconds allowed per PDF candidate")
    add.add_argument("--extract-method", choices=("auto", "reading", "layout", "raw", "ghostscript", "ocr"), default="auto")
    add.add_argument("--ocr-language", default="eng+rus")
    find = sub.add_parser("search")
    find.add_argument("query")
    find.add_argument("--limit", type=int, default=10)
    find.add_argument("--provider", choices=("priority", "russian", "cyberleninka", "openalex-ru", "openalex", "crossref", "arxiv", "semantic-scholar", "all"), default="priority")
    find.add_argument("--json", action="store_true")
    find.add_argument("--local-only", action="store_true", help="search research/index.json without network providers")
    get = sub.add_parser("fetch")
    get.add_argument("key")
    get.add_argument("--email", default=os.environ.get("UNPAYWALL_EMAIL"))
    get.add_argument("--fulltext", action="store_true")
    get.add_argument("--download-timeout", type=int, default=120)
    get.add_argument("--extract-method", choices=("auto", "reading", "layout", "raw", "ghostscript", "ocr"), default="auto")
    get.add_argument("--ocr-language", default="eng+rus")
    text_parser = sub.add_parser("extract")
    text_parser.add_argument("key")
    text_parser.add_argument("--method", choices=("auto", "reading", "layout", "raw", "ghostscript", "ocr"), default="auto")
    text_parser.add_argument("--ocr-language", default="eng+rus")
    web_parser = sub.add_parser("webtext")
    web_parser.add_argument("key")
    web_parser.add_argument("--provider", choices=("auto", "cyberleninka-html", "arxiv-html", "europepmc-jats", "pmc-bioc"), default="auto")
    sub.add_parser("index")
    sub.add_parser("check")
    sub.add_parser("report")
    args = parser.parse_args(argv)
    try:
        if args.command == "add":
            add_source(args)
        elif args.command == "search":
            search(args)
        elif args.command == "fetch":
            fetch(args)
        elif args.command == "extract":
            extract(args)
        elif args.command == "webtext":
            webtext(args)
        elif args.command == "index":
            records = build_research_index(args.papers)
            print(f"indexed sources: {len(records)}")
        elif args.command == "check":
            return 1 if check(args.papers) else 0
        else:
            report(args.papers)
        return 0
    except Exception as exc:
        print(f"research: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
