"""Formatting of structured research metadata as LaTeX bibliography items."""

import re


LATEX_ESCAPE = str.maketrans({
    "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
    "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
})


def escape(value):
    return str(value).translate(LATEX_ESCAPE)


def _initials(given):
    return " ".join(part[0] + "." for part in re.findall(r"[^\s-]+", given or "") if part)


def _author(author):
    return " ".join(filter(None, [escape(author.get("family", "")), _initials(author.get("given", ""))]))


def _author_prefix(authors):
    lead = ", ".join(authors)
    if not lead:
        return ""
    return lead + (" " if lead.endswith(".") else ". ")


def format_bibitem(metadata):
    """Return a deterministic, Russian-style ``\\bibitem`` entry."""
    data = dict(metadata)
    data.update(metadata.get("overrides") or {})
    key = data["key"]
    authors = [_author(a) for a in data.get("authors", [])]
    title = escape(data["title"])
    kind = data["type"]
    year = data.get("year")
    venue = escape(data.get("venue", ""))
    pages = escape(data.get("pages", ""))
    pages = re.sub(r"(?<=\d)-(?=\d)", "--", pages)
    doi = data.get("doi")
    url = data.get("url")
    accessed = data.get("accessed_at")

    if kind == "online":
        text = _author_prefix(authors) + title + " [Электронный ресурс]"
        if venue:
            text += " // " + venue
        if year:
            text += f". --- {year}"
        if url:
            text += r". --- URL: \url{" + str(url).replace("}", r"\}") + "}"
        if accessed:
            text += f" (дата обращения: {escape(accessed)})"
        return f"\\bibitem{{{key}}} {text}."

    text = _author_prefix(authors[:3]) + title
    if len(authors) > 3:
        text += " / " + authors[0] + " [и др.]"
    if venue:
        text += " // " + venue
    if year:
        text += f". --- {year}"
    if pages:
        text += f". --- С. {pages}"
    if doi:
        text += f". --- DOI: {escape(doi)}"
    elif url:
        text += r". --- URL: \url{" + str(url).replace("}", r"\}") + "}"
    return f"\\bibitem{{{key}}} {text}."
