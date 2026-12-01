"""End-to-end CLI, curricula, exercise verifier, and HTML report tests."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tutor_engine.cli import main as cli_main
from tutor_engine.curricula import list_curricula, load_curriculum_session


class TestTutorCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.ex_dir = Path(self.tmp.name) / "exercises"
        self.curricula_dir = Path(__file__).resolve().parent.parent / "curricula"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = [
            "--state-dir",
            str(self.state_dir),
            "--curricula-dir",
            str(self.curricula_dir),
            "--exercises-dir",
            str(self.ex_dir),
            *args,
        ]
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_all_starter_curricula_load_cleanly(self) -> None:
        items = list_curricula(self.curricula_dir)
        self.assertGreaterEqual(len(items), 6)
        for item in items:
            session = load_curriculum_session(item["id"], curricula_dir=self.curricula_dir)
            self.assertGreaterEqual(len(session.subskills), 4)
            self.assertTrue(session.branches, f"{item['id']} expected 2-branch layout")
            self.assertTrue(session.external_prereqs, f"{item['id']} missing external_prereqs")

            ids = {s.id for s in session.subskills}
            by_id = {s.id: s for s in session.subskills}
            for sub in session.subskills:
                self.assertTrue(sub.level5_criteria, f"{item['id']}/{sub.id} missing level5_criteria")
                self.assertGreaterEqual(len(sub.facets), 3, f"{item['id']}/{sub.id} should have >= 3 facets")
                for pid in sub.prereqs:
                    self.assertIn(pid, ids, f"{item['id']}/{sub.id} has unknown prereq '{pid}'")

            # Verify prerequisite graph is acyclic (true DAG)
            visiting: set[str] = set()
            visited: set[str] = set()

            def _dfs(nid: str) -> None:
                self.assertNotIn(nid, visiting, f"Cycle detected in {item['id']} at '{nid}'")
                if nid in visited:
                    return
                visiting.add(nid)
                for pid in by_id[nid].prereqs:
                    _dfs(pid)
                visiting.remove(nid)
                visited.add(nid)

            for sid in ids:
                _dfs(sid)

    def test_full_cli_lifecycle_including_exercise_and_report(self) -> None:
        code, out, _ = self.run_cli("curricula")
        self.assertEqual(code, 0)
        self.assertIn("ocaml-type-system", out)

        code, out, _ = self.run_cli("init", "ocaml", "--curriculum", "ocaml-type-system", "--target", "4")
        self.assertEqual(code, 0)
        self.assertIn("Phase: diagnostic", out)

        code, _, _ = self.run_cli(
            "diagnostic-q", "ocaml", "hm-inference", "--outcome", "pass", "--band", "easy", "--summary", "solid"
        )
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli(
            "diagnostic-q", "ocaml", "value-restriction", "--outcome", "fail", "--band", "medium", "--summary", "missed"
        )
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli(
            "diagnostic-q", "ocaml", "variance-subtyping", "--outcome", "partial", "--band", "hard", "--summary", "vague"
        )
        self.assertEqual(code, 0)

        code, out, _ = self.run_cli(
            "place",
            "ocaml",
            "hm-inference=4",
            "value-restriction=1",
            "variance-subtyping=2",
            "poly-variants=3",
        )
        self.assertEqual(code, 0)
        self.assertIn("████████░░", out)
        self.assertIn("<- current focus", out)

        # Log misconception, exercise, run exercise, check promotion, save/resume, report
        code, _, _ = self.run_cli(
            "misconception", "add", "ocaml", "value-restriction", "Thought let-bindings always generalize"
        )
        self.assertEqual(code, 0)

        code, out, _ = self.run_cli(
            "exercise",
            "create",
            "ocaml",
            "value-restriction",
            "soundness-bug",
            "--lang",
            "python",
            "--prompt",
            "Demonstrate mutable cell type unsoundness",
        )
        self.assertEqual(code, 0)

        # Replace verifier with a real passing test and run it
        verifier = self.ex_dir / "ocaml" / "soundness-bug" / "verify.py"
        verifier.write_text("print('verified soundness counterexample')\n", encoding="utf-8")
        code, out, _ = self.run_cli("exercise", "run", "ocaml", "soundness-bug")
        self.assertEqual(code, 0)
        self.assertIn("PASSED", out)

        code, _, _ = self.run_cli(
            "check",
            "ocaml",
            "value-restriction",
            "--outcome",
            "pass",
            "--kind",
            "exercise",
            "--recall",
            "unprompted",
            "--confidence",
            "0.85",
            "--note",
            "Constructed ref None soundness bug",
        )
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli(
            "check",
            "ocaml",
            "value-restriction",
            "--outcome",
            "pass",
            "--kind",
            "explain",
            "--recall",
            "unprompted",
            "--devil-advocate",
            "held",
            "--confidence",
            "0.9",
            "--note",
            "Defended why eta-expansion restores polymorphism",
        )
        self.assertEqual(code, 0)
        self.assertIn("PROMOTION ELIGIBLE", out)

        code, out, _ = self.run_cli(
            "promote",
            "ocaml",
            "value-restriction",
            "--reason",
            "Demonstrated soundness bug and eta-expansion unprompted",
        )
        self.assertEqual(code, 0)
        self.assertIn("LEVEL UP", out)

        # Test facet add/list CLI
        code, out, _ = self.run_cli("facet", "add", "ocaml", "value-restriction", "eta-exp", "Eta-expansion fix")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("facet", "list", "ocaml", "value-restriction")
        self.assertEqual(code, 0)
        self.assertIn("eta-exp", out)

        # Verify JSON next output
        code, out, _ = self.run_cli("next", "ocaml", "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertIn("action", plan)

        # Export save block & resume into a new slug
        code, save_block, _ = self.run_cli("save", "ocaml")
        self.assertEqual(code, 0)
        save_file = Path(self.tmp.name) / "saved.txt"
        save_file.write_text(save_block, encoding="utf-8")
        code, out, _ = self.run_cli("resume", "--file", str(save_file), "--slug", "ocaml-restored")
        self.assertEqual(code, 0)
        self.assertIn("Restored session 'ocaml-restored'", out)

        # Generate HTML dashboard
        code, out, _ = self.run_cli("report", "ocaml")
        self.assertEqual(code, 0)
        dash = self.state_dir / "ocaml-dashboard.html"
        self.assertTrue(dash.exists())
        html_text = dash.read_text(encoding="utf-8")
        self.assertIn("OCaml Type System", html_text)
        self.assertIn("Calibration (Brier)", html_text)

        # Switch to second undiagnosed branch -> resets phase to diagnostic cleanly
        code, out, _ = self.run_cli("branch", "ocaml", "modules-and-gadts")
        self.assertEqual(code, 0)
        self.assertIn("phase=diagnostic", out)
        code, out, _ = self.run_cli("next", "ocaml", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["diagnostic_count"], 0)

        # Switching back to already-diagnosed first branch restores teaching phase
        code, out, _ = self.run_cli("branch", "ocaml", "core-types")
        self.assertEqual(code, 0)
        self.assertIn("phase=teaching", out)

        # Mid-session subskill add and remove via CLI
        code, out, _ = self.run_cli(
            "subskill", "add", "ocaml", "ocaml-basics", "OCaml syntax & types", "--level", "2", "--position", "start"
        )
        self.assertEqual(code, 0)
        self.assertIn("Added subskill 'ocaml-basics'", out)
        code, out, _ = self.run_cli("subskill", "remove", "ocaml", "ocaml-basics")
        self.assertEqual(code, 0)
        self.assertIn("Removed subskill 'ocaml-basics'", out)

        # Complete branch 1 via pass-final override and verify completed_branches tracking
        code, out, _ = self.run_cli(
            "override",
            "pass-final",
            "ocaml",
            "--approved-by-user",
            "--reason",
            "Completed branch 1 for branch-tracking test",
        )
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("map", "ocaml", "--all-branches")
        self.assertEqual(code, 0)
        self.assertIn("[completed, active]", out)
        code, out, _ = self.run_cli("branch", "ocaml", "modules-and-gadts")
        self.assertEqual(code, 0)
        self.assertIn("phase=diagnostic", out)
        code, out, _ = self.run_cli("branch", "ocaml", "core-types")
        self.assertEqual(code, 0)
        self.assertIn("phase=completed", out)

    def test_open_mode_cli_explicit_mode_thesis_and_history_curriculum(self) -> None:
        # Custom topic without --mode is refused so the model makes an explicit judgment call
        code, _, err = self.run_cli(
            "init",
            "weimar",
            "--topic",
            "Weimar Republic Collapse",
            "--subskill",
            "versailles:Versailles & Reparations",
        )
        self.assertEqual(code, 1)
        self.assertIn("--mode exact|open is required", err)

        # Custom topic with explicit --mode open succeeds
        code, out, _ = self.run_cli(
            "init",
            "weimar",
            "--topic",
            "Weimar Republic Collapse",
            "--mode",
            "open",
            "--subskill",
            "versailles:Versailles & Reparations",
            "--subskill",
            "depression:1929 Depression & Deflation",
        )
        self.assertEqual(code, 0)
        self.assertIn("Mode: open", out)

        # Override mode via CLI
        code, out, _ = self.run_cli("mode", "weimar", "exact")
        self.assertEqual(code, 0)
        self.assertIn("Mode set to 'exact'", out)

        # Load starter open-mode curriculum
        code, out, _ = self.run_cli("init", "rome", "--curriculum", "fall-of-roman-republic")
        self.assertEqual(code, 0)
        self.assertIn("Mode: open", out)

        code, _, _ = self.run_cli("place", "rome", "gracchi-norms=3", "marius-client-armies=2")
        self.assertEqual(code, 0)

        code, out, _ = self.run_cli(
            "thesis",
            "add",
            "rome",
            "gracchi-norms",
            "Senatorial refusal to compromise triggered the norm spiral",
            "--confidence",
            "0.7",
            "--crux",
            "Evidence of viable land-reform compromises rejected by Tiberius",
        )
        self.assertEqual(code, 0)
        self.assertIn("Logged thesis th-001", out)

        code, out, _ = self.run_cli(
            "check",
            "rome",
            "gracchi-norms",
            "--outcome",
            "partial",
            "--kind",
            "explain",
            "--flaw",
            "missed_counterevidence",
            "--note",
            "Didn't address Octavius veto deposition",
        )
        self.assertEqual(code, 0)
        self.assertIn("flaw=missed_counterevidence", out)

        code, out, _ = self.run_cli(
            "exercise",
            "create",
            "rome",
            "gracchi-norms",
            "steelman-optimate",
            "--lang",
            "essay",
            "--prompt",
            "Steelman the optimate constitutional objection in 1 paragraph.",
        )
        self.assertEqual(code, 0)
        resp_file = self.ex_dir / "rome" / "steelman-optimate" / "response.md"
        resp_file.write_text("# Response\nDeposing a tribune broke sacrosanctity.\n", encoding="utf-8")
        code, out, _ = self.run_cli("exercise", "run", "rome", "steelman-optimate")
        self.assertEqual(code, 0)
        self.assertIn("PASSED", out)

        code, _, _ = self.run_cli("report", "rome")
        self.assertEqual(code, 0)
        html_text = (self.state_dir / "rome-dashboard.html").read_text(encoding="utf-8")
        self.assertIn("Thesis &amp; Crux Ledger", html_text)
        self.assertIn("mode=open", html_text)

        # Override refused without --requested-by-user
        code, _, err = self.run_cli("override", "level", "rome", "marius-client-armies", "4", "--reason", "skip")
        self.assertEqual(code, 1)
        self.assertIn("--requested-by-user", err)

        # Override succeeds with --requested-by-user and renders in list + dashboard
        code, out, _ = self.run_cli(
            "override",
            "level",
            "rome",
            "marius-client-armies",
            "4",
            "--requested-by-user",
            "--reason",
            "User asked to bump Marius to 4 and move on",
        )
        self.assertEqual(code, 0)
        self.assertIn("Override ovr-001 applied", out)
        self.assertIn("████████░░", out)

        # Tutor-proposed override approved by user logs cleanly
        code, out, _ = self.run_cli(
            "override",
            "rule",
            "rome",
            "--subskill",
            "gracchi-norms",
            "--approved-by-user",
            "--proposed-by-tutor",
            "--reason",
            "Tutor proposed skipping extra recall check; user approved",
        )
        self.assertEqual(code, 0)
        self.assertIn("tutor-proposed, user-approved", out)

        code, out, _ = self.run_cli("override", "list", "rome")
        self.assertEqual(code, 0)
        self.assertIn("ovr-001", out)

        code, _, _ = self.run_cli("report", "rome")
        self.assertEqual(code, 0)
        html_text = (self.state_dir / "rome-dashboard.html").read_text(encoding="utf-8")
        self.assertIn("User-Requested Overrides", html_text)
        self.assertIn("Knowledge Graph &amp; Frontier", html_text)

        # CLI graph & prereq add/remove + cycle guard
        code, out, _ = self.run_cli("graph", "rome")
        self.assertEqual(code, 0)
        self.assertIn("Layer 0 (foundations):", out)
        self.assertIn("Summary:", out)

        # Attempting to add a cycle on existing DAG fails cleanly
        code, _, err = self.run_cli("prereq", "add", "rome", "republican-constitution", "gracchi-norms")
        self.assertEqual(code, 1)
        self.assertIn("cycle", err.lower())

        # Explicit FIRe encompass weight CLI
        code, out, _ = self.run_cli("encompass", "set", "rome", "gracchi-norms", "republican-constitution", "0.75")
        self.assertEqual(code, 0)
        self.assertIn("0.75", out)
        code, out, _ = self.run_cli("encompass", "remove", "rome", "gracchi-norms", "republican-constitution")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
