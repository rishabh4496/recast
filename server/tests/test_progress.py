"""Tests for the moving panel of the install and the update."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import progress, setup

STEPS = ["PyTorch", "Python packages", "Models and engine"]


class PanelTests(unittest.TestCase):
    def run_panel(self, work, root="nowhere"):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"RECAST_TERMINAL": "live"}), contextlib.redirect_stdout(out):
            panel = progress.Panel(root, "Updating Recast")
            panel.begin(STEPS)
            work(panel)
        return panel, out.getvalue()

    def test_last_picture_stays_with_the_news(self):
        def work(panel):
            panel.output("New commits", "A model manager")
            for name in STEPS:
                panel.start(name)
                panel.finish(name, "unchanged", 0.1)
            panel.end(True, 1)
        _, text = self.run_panel(work)
        last = text[text.rindex("Updating Recast"):]
        self.assertIn("A model manager", last)
        self.assertIn("3/3", last)

    def test_failure_marks_the_step_and_shows_what_the_command_said(self):
        def work(panel):
            panel.start("PyTorch")
            panel.output("Command", "Error: the disk is full")
            panel.end(False, 1)
        panel, text = self.run_panel(work)
        self.assertEqual(panel.steps["PyTorch"]["state"], "failed")
        self.assertIn("error: the disk is full", text)
        self.assertNotIn("Error:", text)    # only setup.py itself prints that, once: it stops Pinokio

    def test_lines_of_the_running_command_are_shown_and_the_engines_translated(self):
        def work(panel):
            panel.start("PyTorch")
            panel.running("PyTorch", "Downloading torch (3.1GiB)")
            self.assertEqual(panel.line, "Downloading torch (3.1GiB)")
            panel.running("PyTorch", "   ")
            self.assertEqual(panel.line, "Downloading torch (3.1GiB)")
            panel.finish("PyTorch", "done", 1)
            panel.start("Models and engine")
            panel.running("Models and engine", "Number of CUDA devices: 1")
            self.assertEqual(panel.line, "")
            panel.end(True, 1)
        self.run_panel(work)

    def test_the_theme_of_the_app_is_used(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "data").mkdir()
            wanted = progress.screen.themes()[-1]
            (Path(folder) / "data/terminal.json").write_text('{"theme": "%s"}' % wanted, encoding="utf-8")
            self.assertEqual(progress.Panel(folder, "x").theme, wanted)
            (Path(folder) / "data/terminal.json").write_text("[broken", encoding="utf-8")
            self.assertEqual(progress.Panel(folder, "x").theme, progress.screen.themes()[0])

    def test_plain_lines_without_a_terminal_or_when_the_panel_fails(self):
        with mock.patch.dict(os.environ, {"RECAST_TERMINAL": "plain"}):
            self.assertIs(type(setup.choose_screen("nowhere", "x")), setup.Screen)
        with mock.patch.object(progress, "Panel", side_effect=OSError):
            self.assertIs(type(setup.choose_screen("nowhere", "x")), setup.Screen)


if __name__ == "__main__":
    unittest.main()
