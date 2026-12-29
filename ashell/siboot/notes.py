"""siboot's release notes, as About › Release notes and the update's "What's
new" show them: SideInstaller's version log (ReleaseNotes.swift). SideInstaller
reads GitHub's releases; siboot's are ashell/CHANGELOG.md, published beside
the build, so they're a newer version's too."""

import re

from . import http

PAGE = "https://github.com/kiddreads/siboot-bt/blob/main/ashell/CHANGELOG.md"

INLINE = re.compile(r"\*\*(?P<strong>.+?)\*\*|`(?P<code>[^`]+)`|\[(?P<text>[^\]]+)\]\((?P<to>https?://[^)\s]+)\)"
                    r"|(?P<url>https?://[^\s<>()]+[^\s<>().,;:!?])")


def inline(text):
    """A block's text in pieces: a string, or {"strong"}, {"code"} or {"text",
    "url"}."""
    out, at = [], 0
    for m in INLINE.finditer(text):
        out += [text[at:m.start()]] if m.start() > at else []
        if m["strong"] or m["code"]:
            out.append({"strong": m["strong"]} if m["strong"] else {"code": m["code"]})
        else:
            out.append({"text": m["text"] or m["url"], "url": m["to"] or m["url"]})
        at = m.end()
    return out + ([text[at:]] if at < len(text) else [])


def blocks(lines):
    """Markdown lines as ["heading" | "item" | "text", how deep, pieces],
    the parts the notes are written in; a wrapped line goes on with the item
    or paragraph above it."""
    out, indents, open_ = [], [], False
    for line in lines:
        text = line.strip()
        if not text:
            open_ = False
            continue
        heading = re.fullmatch(r"#{1,6} +(.+?):?", text)
        item = re.fullmatch(r"[-*+] +(.+)", text)
        if heading:
            out.append(["heading", 0, heading[1]])
            indents, open_ = [], False
        elif item:
            indent = len(line) - len(line.lstrip())
            while indents and indents[-1] > indent:
                indents.pop()
            if not indents or indents[-1] != indent:
                indents.append(indent)
            out.append(["item", len(indents) - 1, item[1]])
            open_ = True
        elif open_:
            out[-1][2] += " " + text
        else:
            out.append(["text", 0, text])
            indents, open_ = [], True
    return [[kind, depth, inline(text)] for kind, depth, text in out]


def versions(text):
    """[{"version", "date", "blocks"}] from CHANGELOG.md: a "## 2.5.0 (December
    2026)" line and what follows it."""
    out, lines = [], []
    for line in text.splitlines():
        m = re.fullmatch(r"## (\d\S*)(?: \((.+)\))?\s*", line)
        if m:
            lines = []
            out.append({"version": m[1], "date": m[2] or "", "lines": lines})
        else:
            lines.append(line)
    return [{"version": v["version"], "date": v["date"], "blocks": blocks(v["lines"])} for v in out]


def read(client, bases):
    """The published notes, from the first of `bases` that has them."""
    for base in bases:
        try:
            r = client.get(base + "/ashell/CHANGELOG.md")
            found = versions(r.text()) if r.ok else []
        except http.HttpError:
            continue
        if found:
            return found
    raise RuntimeError("Couldn't load the release notes. Check your connection and try again.")
