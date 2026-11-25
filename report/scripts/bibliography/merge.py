#!/usr/bin/env python3
"""Merge manual and structured sources in first-citation order."""

import argparse
import json
import os
import re
import sys
import tempfile
from collections import OrderedDict
from pathlib import Path

from formatter import format_bibitem
from validate import ValidationError, normalize_doi, validate_metadata


class BibliographyError(RuntimeError):
    pass


IGNORED_ENVS = ("verbatim", "lstlisting", "minted")
# These inputs are build products (CSV table renderer and listings processor),
# not authored document sources.  Bibliography traversal must not require them
# to exist before their own Makefile targets have run.
GENERATED_INPUT_PREFIXES = ("tables/", "listings/", "build/tables/", "build/listings/")


def mask_inactive(text):
    """Blank comments, literal environments and simple ``\\iffalse`` blocks."""
    for env in IGNORED_ENVS:
        text = re.sub(rf"\\begin\{{{env}\}}.*?\\end\{{{env}\}}", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    # Nested TeX conditionals need a parser; this handles the conventional inactive block.
    old = None
    while old != text:
        old = text
        text = re.sub(r"\\iffalse\b.*?\\fi\b", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"(?<!\\)%[^\n]*", "", text)


def _resolve_include(current, root, name):
    candidate = Path(name.strip())
    if candidate.suffix != ".tex":
        candidate = candidate.with_suffix(".tex")
    options = [current.parent / candidate, root / candidate]
    for option in options:
        if option.is_file():
            return option.resolve()
    raise BibliographyError(f"{current}: included TeX file not found: {name}")


def scan_document(main):
    """Return ordered ``(key, file, line)`` citations following input/include order."""
    main = Path(main).resolve()
    root = main.parent
    result, stack = [], []

    token = re.compile(
        r"\\(?:input|include)\s*\{(?P<include>[^}]+)\}"
        r"|\\cite(?:\s*\[[^]]*\])?\s*\{(?P<cite>[^}]+)\}"
        r"|\\sourcepages\s*\{(?P<source>[^}]+)\}\s*\{[^}]*\}"
    )

    def visit(path):
        path = path.resolve()
        if path in stack:
            chain = " -> ".join(str(p) for p in stack + [path])
            raise BibliographyError(f"cyclic TeX include: {chain}")
        stack.append(path)
        try:
            text = mask_inactive(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise BibliographyError(f"cannot read {path}: {exc}") from exc
        for match in token.finditer(text):
            if match.group("include") is not None:
                include_name = match.group("include").strip()
                # This is the generated output and cannot contain document citations.
                if Path(include_name).stem == "bibliography":
                    continue
                normalized_include = include_name.replace("\\", "/").lstrip("./")
                if normalized_include.startswith(GENERATED_INPUT_PREFIXES):
                    continue
                visit(_resolve_include(path, root, include_name))
            else:
                raw = match.group("cite") or match.group("source")
                for key in (part.strip() for part in raw.split(",")):
                    # Macro parameter placeholders (for example the implementation of
                    # \sourcepages) are definitions, not document citations.
                    if key and not re.fullmatch(r"#\d+", key):
                        result.append((key, path, text.count("\n", 0, match.start()) + 1))
        stack.pop()

    visit(main)
    return result


def parse_manual(path):
    path = Path(path)
    if not path.exists():
        return OrderedDict()
    text = path.read_text(encoding="utf-8")
    begin = re.search(r"\\begin\{thebibliography\}\{[^}]*\}", text)
    end = re.search(r"\\end\{thebibliography\}", text)
    if begin or end:
        if not (begin and end and begin.end() <= end.start()):
            raise BibliographyError(f"{path}: malformed thebibliography environment")
        text = text[begin.end():end.start()]
    matches = list(re.finditer(r"(?m)^\s*\\bibitem\s*\{([^}]+)\}", text))
    items = OrderedDict()
    for i, match in enumerate(matches):
        key = match.group(1).strip()
        if key in items:
            raise BibliographyError(f"{path}: duplicate manual key '{key}'")
        finish = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        items[key] = text[match.start():finish].strip()
    return items


def load_auto(papers_dir):
    records, dois = {}, {}
    for path in sorted(Path(papers_dir).glob("*/metadata.json")):
        try:
            data = validate_metadata(json.loads(path.read_text(encoding="utf-8")), path)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            raise BibliographyError(str(exc)) from exc
        key = data["key"]
        if key in records:
            raise BibliographyError(f"{path}: duplicate automatic key '{key}'")
        if path.parent.name != key:
            raise BibliographyError(f"{path}: directory name must equal metadata key '{key}'")
        records[key] = data
        doi = normalize_doi(data.get("doi"))
        if doi:
            if doi in dois:
                print(f"warning: duplicate DOI {doi}: {dois[doi]} and {key}", file=sys.stderr)
            else:
                dois[doi] = key
    return records


def render(main, manual_path, papers_dir, include_all=False):
    manual = parse_manual(manual_path)
    automatic = load_auto(papers_dir)
    for key in manual.keys() & automatic.keys():
        print(f"warning: key '{key}' exists in manual and automatic sources; using manual text", file=sys.stderr)
    manual_dois = {}
    for key, item in manual.items():
        match = re.search(r"(?:doi:\s*|doi\.org/)(10\.\d{4,9}/[^\s}]+)", item, re.I)
        if match:
            manual_dois[normalize_doi(match.group(1))] = key
    for key, data in automatic.items():
        doi = normalize_doi(data.get("doi"))
        if doi and doi in manual_dois and manual_dois[doi] != key:
            print(f"warning: duplicate DOI {doi}: manual '{manual_dois[doi]}' and automatic '{key}'", file=sys.stderr)

    available = set(manual) | set(automatic)
    ordered = []
    for key, path, line in scan_document(main):
        if key not in available:
            raise BibliographyError(f"{path}:{line}: unknown citation key '{key}'")
        if key not in ordered:
            ordered.append(key)
    if include_all:
        ordered.extend(key for key in manual if key not in ordered)
        ordered.extend(key for key in sorted(automatic) if key not in ordered)
    width = max(1, len(str(len(ordered))))
    entries = [manual[key] if key in manual else format_bibitem(automatic[key]) for key in ordered]
    body = "\n\n".join(entries)
    return "\\begin{thebibliography}{" + "9" * width + "}\n\t\\vspace{-1\\baselineskip}\n\n" + body + "\n\n\\end{thebibliography}\n"


def atomic_write(path, content):
    path = Path(path)
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--main", required=True)
    parser.add_argument("--manual", required=True)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--include-all", action="store_true")
    args = parser.parse_args(argv)
    try:
        content = render(args.main, args.manual, args.papers, args.include_all)
        changed = atomic_write(args.output, content)
        print(f"bibliography: {'updated' if changed else 'unchanged'} {args.output}")
        return 0
    except BibliographyError as exc:
        print(f"bibliography: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
