"""The update looked for at each start, and siboot's release notes: the ones
published with it read as About shows them.

    python3 -I tests/test_updates.py"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_tools import Case  # noqa: E402
from siboot import VERSION, http, notes, update  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Client:
    """Answers each address with a text, or fails with its error."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def get(self, url):
        self.asked.append(url)
        answer = self.answers.get(url)
        if isinstance(answer, Exception):
            raise answer
        return mock.Mock(ok=answer is not None, status=200 if answer else 404, text=lambda: answer or "")


class Updates(Case):
    def look(self, answers, running="aa" * 32):
        """What `update.newer` says with install.sh as `answers` has it."""
        client = Client({base + "/ashell/install.sh": a for base, a in answers.items()})
        self.patch(update, "installed", lambda: True)
        self.patch(update, "current", lambda: "siboot.zip")
        self.patch(update, "sha256_of", lambda path: running)
        self.patch(update, "bases", lambda: ["https://one", "https://two"])
        self.patch(update.catalog, "client", lambda timeout: client)
        return update.newer()

    def test_which_build_is_newer(self):
        line = lambda sha, version: "SHA256=%s\nVERSION=%s\n" % (sha * 32, version)
        self.assertEqual(self.look({"https://one": line("bb", "99.1.0")}), "99.1.0")
        self.assertIsNone(self.look({"https://one": line("aa", VERSION)}), "this one")
        self.assertEqual(self.look({"https://one": line("bb", VERSION)}), VERSION, "built again")
        self.assertIsNone(self.look({"https://one": line("bb", "1.0.0")}), "an old copy of install.sh")
        # The first place that answers decides; nothing said when none does.
        self.assertEqual(self.look({"https://one": http.HttpError("blocked"), "https://two": line("bb", "99.0.0")}), "99.0.0")
        self.assertIsNone(self.look({"https://one": "<html>", "https://two": http.HttpError("blocked")}))

    def test_the_banner(self):
        self.patch(update, "newer", lambda: "99.0.0")
        self.assertIsNone(self.siboot.snapshot()["update"])
        self.siboot.look_for_update()
        self.until(lambda: self.siboot.snapshot()["update"] == "99.0.0")
        self.act("update_dismiss")
        self.assertIsNone(self.siboot.snapshot()["update"])

    def test_not_looked_for_from_source(self):
        self.patch(update, "bases", lambda: self.fail("siboot doesn't run from its install here"))
        self.assertIsNone(update.newer())


class Notes(Case):
    def test_blocks(self):
        lines = ["- **Bold**: a", "  wrapped line with `code`", "  - deeper [link](https://a.b/c)", "- back", "",
                 "### Fixed:", "", "See https://x.y/z.", "and more"]
        self.assertEqual(notes.blocks(lines), [
            ["item", 0, [{"strong": "Bold"}, ": a wrapped line with ", {"code": "code"}]],
            ["item", 1, ["deeper ", {"text": "link", "url": "https://a.b/c"}]],
            ["item", 0, ["back"]], ["heading", 0, ["Fixed"]],
            ["text", 0, ["See ", {"text": "https://x.y/z", "url": "https://x.y/z"}, ". and more"]]])

    def test_the_changelog(self):
        """The one published with this build names it first."""
        with open(os.path.join(HERE, "CHANGELOG.md"), encoding="utf-8") as f:
            text = f.read()
        found = notes.versions(text)
        self.assertEqual(found[0]["version"], VERSION.split("-")[0])
        self.assertEqual([v["version"] for v in found], sorted((v["version"] for v in found), reverse=True,
                                                             key=update.catalog.version_numbers))
        self.assertTrue(all(v["blocks"] and v["date"] for v in found))
        self.patch(update, "bases", lambda: ["https://one", "https://two"])
        self.patch(update.catalog, "client", lambda timeout: Client({"https://two/ashell/CHANGELOG.md": text}))
        self.assertEqual(self.act("notes")["notes"], found)
        self.patch(update.catalog, "client", lambda timeout: Client({}))
        self.assertEqual(self.act("notes"), {"ok": False, "message": "Couldn't load the release notes. Check your "
                                                                    "connection and try again."})


if __name__ == "__main__":
    unittest.main()
