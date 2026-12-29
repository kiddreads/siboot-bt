"""Takes out of each log line what nobody debugging needs and a shared log
shouldn't carry (SideInstaller's LogRedactor, for the lines siboot writes): a
link's query and sign-in, Apple IDs, UDIDs, and the names in a team or a
certificate. What a report needs stays: hosts and paths, versions, states,
errors, the team ID.

Links go first: `pass@host` would be read as an address, and half the
password kept."""

import re


def mask_apple_id(text):
    """`a***z@example.com`, or a phone number's last two digits."""
    local, at, domain = text.strip().rpartition("@")
    if not at:
        digits = re.sub(r"\D", "", text)
        return "•••" + digits[-2:] if len(digits) > 2 else "•••"
    return "%s***%s@%s" % (local[:1], local[-1:] if len(local) > 2 else "", domain)


def mask_udid(udid):
    """The chip's prefix (`00008120-`) and the last four: two logs can still
    be matched to one device."""
    head, dash, tail = udid.partition("-")
    return "%s-…%s" % (head, tail[-4:]) if dash and len(head) == 8 else "…" + udid[-4:]


def _without_query(rest):
    """A link's query or fragment with a marker in place of what it carried.
    Punctuation after it is the sentence's."""
    carried = rest.rstrip(".,;:!?)]}…'>`")
    return carried[0] + "‹redacted›" + rest[len(carried):] if len(carried) > 1 else rest


def _link(m):
    return m[1] + m[3] + m[4] + _without_query(m[5] or "")


RULES = (
    # Links: a private or signed one carries its secret in the query, whatever the parameter is called, and a server's
    # sign-in can sit before the host.
    (re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]{0,31}://)([^\s/?#\"<>]*@)?([^\s/?#@\"'<>]*)([^\s?#\"'<>]*)([?#][^\s\"]*)?"), _link),
    # A query with no such link before it: no scheme, or a space in its path.
    (re.compile(r"(?<=[^\s?#\"])\?[^\s\"=&?#]{1,64}=[^\s\"]*"), lambda m: _without_query(m[0])),
    (re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}\b"), lambda m: mask_udid(m[0])),
    (re.compile(r"[A-Za-z0-9._%+*-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), lambda m: mask_apple_id(m[0])),
    # A personal team and a certificate are named after their owner. The team ID stays: bundle identifiers carry it.
    (re.compile(r"\b(team:? )[^\n]+ (\([A-Z0-9]{10}\))"), lambda m: m[1] + "‹name› " + m[2]),
    (re.compile(r"\b((?:Apple|iPhone|Mac) (?:Develop\w+|Distribution): )[^\n(]+( \()"), lambda m: m[1] + "‹name›" + m[2]),
)


def redact(text):
    for pattern, put in RULES:
        text = pattern.sub(put, text)
    return text
