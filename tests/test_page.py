"""The Director page's script parses (a quote slip breaks the whole page). Uses node when it is installed."""
import re
import shutil
import subprocess
import unittest

from helpers import ROOT


class PageScript(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_script_parses(self):
        html = (ROOT / "comfy_runner_ui.html").read_text(encoding="utf8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertTrue(scripts)
        for js in scripts:
            p = subprocess.run(["node", "--check", "-"], input=js, capture_output=True, text=True, encoding="utf8")
            self.assertEqual(p.returncode, 0, p.stderr[-800:])
