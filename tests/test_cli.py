"""End-to-end CLI, knowledge graph, profile, and media tests."""

from __future__ import annotations

import gzip
import http.client
import io
import json
import os
import re
import socket
import threading
import time
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tutor_engine.cli import _print_next_action, main as cli_main
from tutor_engine.media import search_wikimedia
from tutor_engine.models import Session, Subskill


class TestTutorCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ANTIGRAVITY_AGENT", None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = [
            "--state-dir",
            str(self.state_dir),
            *args,
        ]
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def set_level(self, slug: str, *skills: str, level: int = 4) -> None:
        for sid in skills:
            code, _, err = self.run_cli(
                "override", "level", slug, sid, str(level), "--approved-by-user", "--reason", "test setup"
            )
            self.assertEqual(code, 0, err)

    def test_course_saved_with_an_unknown_check_field_still_opens(self) -> None:
        self.run_cli("init", "algebra", "--topic", "Algebra", "--mode", "exact", "--subskill", "groups:Groups")
        self.run_cli("place", "algebra", "groups=1")
        self.run_cli("check", "algebra", "groups", "--outcome", "pass", "--kind", "explain")
        path = self.state_dir / "algebra.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["checks"][0]["transfer"] = None
        path.write_text(json.dumps(data), encoding="utf-8")

        code, out, err = self.run_cli("resume", "algebra")
        self.assertEqual(code, 0, err)
        self.assertIn("Algebra", out)

    def test_shortened_flags_are_refused(self) -> None:
        self.run_cli("init", "algebra", "--topic", "Algebra", "--mode", "exact", "--subskill", "groups:Groups")
        with self.assertRaises(SystemExit):
            self.run_cli("override", "level", "algebra", "groups", "4", "--a", "--reason", "skip")

    def test_text_may_start_with_a_dash(self) -> None:
        self.run_cli("init", "algebra", "--topic", "Algebra", "--mode", "exact", "--subskill", "groups:Groups")
        self.run_cli("place", "algebra", "groups=1")
        path = self.state_dir / "algebra.json"
        check = ("check", "algebra", "groups", "--outcome", "pass")
        for text in ("-1/2", "-2x", "-5%", "-sin(x)", "-∞", "-x", "-h/2", "-3", "-2x + 3"):
            code, _, err = self.run_cli(*check, "--question", text, "--answer", text, "--note", text)
            self.assertEqual(code, 0, err)
            saved = json.loads(path.read_text(encoding="utf-8"))["checks"][-1]
            self.assertEqual([saved["question"], saved["answer"], saved["note"]], [text] * 3)
        before = path.read_bytes()
        for wrong in (
            ("--answer", "--note", "x"),  # a forgotten value
            ("--answer", "-note", "x"),
            ("--answer", "-note"),
            ("--answer", "x", "--ntoe", "y"),  # a mistyped flag
            ("--answer", "x", "-ntoe", "y"),
            ("--answer", "x", "-x"),
        ):
            with self.subTest(wrong), self.assertRaises(SystemExit):
                self.run_cli(*check, *wrong)
        # Only the value of a flag may start with a dash. As a course, "-algebra" would become "algebra".
        for wrong in (("subskill", "remove", "-algebra", "groups"), ("misconception", "add", "algebra", "groups", "-ntoe")):
            with self.subTest(wrong), self.assertRaises(SystemExit):
                self.run_cli(*wrong)
        self.assertEqual(path.read_bytes(), before)

    def test_full_cli_lifecycle(self) -> None:
        code, out, _ = self.run_cli(
            "init",
            "ocaml",
            "--topic",
            "OCaml Type System & Module Architecture",
            "--mode",
            "exact",
            "--target",
            "4",
            "--branch",
            "core-types:Core Type System",
            "--branch",
            "modules-and-gadts:Modules & GADTs",
            "--subskill",
            "core-types/hm-inference:Hindley-Milner Inference",
            "--subskill",
            "core-types/value-restriction:Value Restriction",
            "--subskill",
            "core-types/variance-subtyping:Variance & Subtyping",
            "--subskill",
            "core-types/poly-variants:Polymorphic Variants",
            "--subskill",
            "modules-and-gadts/functors:Functors & First-Class Modules",
            "--subskill",
            "modules-and-gadts/gadts:GADTs",
        )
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
        self.assertIn("go back over every opening answer", out)
        self.assertIn("  - wrong or not known. missed\n  - half right. vague\n", out)
        self.assertIn("levels are guesses: poly-variants", out)
        self.assertEqual(code, 0)
        self.assertIn("Placed at 3 for now: hm-inference", out)
        self.assertNotIn("████████░░", out)
        self.assertIn("<- current focus", out)

        # Log misconception and check promotion
        code, _, _ = self.run_cli(
            "misconception", "add", "ocaml", "value-restriction", "Thought let-bindings always generalize"
        )
        self.assertEqual(code, 0)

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
            "--note",
            "Constructed ref None soundness bug",
        )
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli("check", "ocaml", "poly-variants", "--outcome", "partial", "--kind", "flaw-find")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("explain", "ocaml", "poly-variants", "--reason", "Two half-right answers in a row")
        self.assertEqual(code, 0)
        self.assertIn("reason=Two half-right answers in a row", out)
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

    def test_open_mode_cli_explicit_mode_thesis_and_graph(self) -> None:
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

        # Create open-mode session with prerequisite DAG
        code, out, _ = self.run_cli(
            "init",
            "rome",
            "--topic",
            "Fall of the Roman Republic",
            "--mode",
            "open",
            "--subskill",
            "republican-constitution:Republican Constitution & Checks|Constitution",
            "--subskill",
            "gracchi-norms:Gracchi & Political Norms",
            "--subskill",
            "marius-client-armies:Marius & Client Armies",
        )
        self.assertEqual(code, 0)
        self.assertIn("Mode: open", out)
        code, _, _ = self.run_cli("prereq", "add", "rome", "gracchi-norms", "republican-constitution")
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli("prereq", "add", "rome", "marius-client-armies", "gracchi-norms")
        self.assertEqual(code, 0)

        code, out, _ = self.run_cli("place", "rome", "republican-constitution=3", "gracchi-norms=3", "marius-client-armies=2")
        self.assertEqual(code, 0)
        self.assertNotIn("0 unaware . 1 heard of it", out)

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

        # Interactive HTML knowledge graph widget export
        graph_html_path = self.state_dir / "rome-graph.html"
        code, out, _ = self.run_cli("graph", "rome", "--html", str(graph_html_path))
        self.assertEqual(code, 0)
        graph_html = graph_html_path.read_text(encoding="utf-8")
        self.assertIn("const GRAPH =", graph_html)
        self.assertIn("Advanced display", graph_html)
        self.assertIn("contextmenu", graph_html)
        self.assertIn("Republican Constitution & Checks", graph_html)
        self.assertIn('"lines":["Constitution"]', graph_html)
        self.assertIn("const STATE =", graph_html)
        self.assertNotIn('"u":', graph_html)  # no level-up animation on non-promotion turn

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

        # Branch full name + custom short_name pill in graph HTML
        code, _, _ = self.run_cli(
            "init",
            "branched-demo",
            "--topic",
            "Branched Demo",
            "--mode",
            "exact",
            "--branch",
            "b1:Current, Resistance & DC Circuits|DC Circuits",
            "--branch",
            "b2:Magnetism, AC & Electronics|Magnetism & AC",
            "--subskill",
            "b1/s1:Current & Ohm's Law|Ohm's Law",
            "--subskill",
            "b2/s2:AC & Transformers",
        )
        self.assertEqual(code, 0)
        bgraph_path = self.state_dir / "branched-demo.html"
        code, _, _ = self.run_cli("graph", "branched-demo", "--html", str(bgraph_path))
        self.assertEqual(code, 0)
        bhtml = bgraph_path.read_text(encoding="utf-8")
        self.assertIn("B1 DC Circuits", bhtml)
        self.assertIn("B2 Magnetism & AC", bhtml)
        self.assertIn("B1 · Current, Resistance & DC Circuits", bhtml)

        # Tall col-0 with small connected subgraph keeps children tight near their parent (no sagging spread)
        code, _, _ = self.run_cli(
            "init",
            "compact-dag",
            "--topic",
            "Compact DAG",
            "--mode",
            "open",
            "--branch",
            "b1:Branch One|B1",
            "--branch",
            "b2:Branch Two|B2",
            "--subskill",
            "b1/root:Root",
            "--subskill",
            "b1/c1:Child One",
            "--subskill",
            "b1/c2:Child Two",
            "--subskill",
            "b1/leaf:Leaf",
            "--subskill",
            "b2/u1:Unwired 1",
            "--subskill",
            "b2/u2:Unwired 2",
            "--subskill",
            "b2/u3:Unwired 3",
            "--subskill",
            "b2/u4:Unwired 4",
            "--subskill",
            "b2/u5:Unwired 5",
            "--subskill",
            "b2/u6:Unwired 6",
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.run_cli("prereq", "add", "compact-dag", "c1", "root")[0], 0)
        self.assertEqual(self.run_cli("prereq", "add", "compact-dag", "c2", "root")[0], 0)
        self.assertEqual(self.run_cli("prereq", "add", "compact-dag", "leaf", "c1")[0], 0)
        self.assertEqual(self.run_cli("prereq", "add", "compact-dag", "leaf", "c2")[0], 0)
        code, chtml, _ = self.run_cli("graph", "compact-dag", "--html", "-")
        self.assertEqual(code, 0)
        graph_line = next(line for line in chtml.splitlines() if line.startswith("const GRAPH = "))
        graph_obj = json.loads(graph_line.removeprefix("const GRAPH = ").rstrip(";"))
        nodes_by_id = {n["id"]: n for n in graph_obj["nodes"]}
        self.assertEqual(nodes_by_id["root"]["row"], 0.5)
        self.assertEqual(nodes_by_id["c1"]["row"], 0.0)
        self.assertEqual(nodes_by_id["c2"]["row"], 1.0)
        self.assertEqual(nodes_by_id["leaf"]["row"], 0.5)
        self.assertEqual(nodes_by_id["u1"]["row"], 2.0)

        # Hyphenated labels wrap cleanly after hyphens instead of overflowing the card
        from tutor_engine.graph_widget import _card_lines

        self.assertEqual(_card_lines("Counter-Coalitions"), ["Counter-", "Coalitions"])
        self.assertEqual(_card_lines("Coup-Proofing"), ["Coup-", "Proofing"])
        self.assertEqual(_card_lines("High-Freq Trading"), ["High-Freq", "Trading"])
        self.assertEqual(_card_lines("Meta-Rule"), ["Meta-Rule"])

    def test_branch_ids_work_wherever_a_skill_is_named(self) -> None:
        course = (
            "--topic", "T", "--mode", "exact", "--branch", "b1:One", "--branch", "b2:Two",
            "--subskill", "b1/x:X", "--subskill", "b1/y:Y", "--subskill", "b1/z:Z", "--subskill", "b2/w:W",
        )
        saved = []
        for x, y, z in (("x", "y", "z"), ("b1/x", "b1/y", "b1/z")):
            code, _, err = self.run_cli(
                "init", "t", *course, "--overwrite", "--goal", f"{x}:do x", "--prereq", f"{y}:{x},{z}",
                "--encompass", f"{y}:{x}:0.5", "--facet", f"{x}:f/1:part",
            )
            self.assertEqual(code, 0, err)
            for command in (
                ("diagnostic-q", "t", x, "--outcome", "fail", "--add-mc", "m"),
                ("subskill", "goal", "t", z, "do z"),
                ("subskill", "add", "t", "b1/new", "New", "--prereq", x),
                ("prereq", "remove", "t", y, z),
                ("encompass", "remove", "t", y, x),
                ("facet", "add", "t", y, "b1/x", "part"),
                ("place", "t", f"{x}=1", f"{y}=2", "--focus", x),
                ("check", "t", x, "--outcome", "pass", "--kind", "explain"),
                ("check", "t", x, "--outcome", "pass", "--kind", "predict"),
                ("promote", "t", x, "--reason", "r"),
                ("explain", "t", x),
                ("thesis", "add", "t", x, "claim"),
                ("override", "level", "t", y, "3", "--approved-by-user", "--reason", "r"),
                ("review", "skip", f"t/{y}"),
                ("subskill", "remove", "t", z),
                ("focus", "t", x),
            ):
                code, _, err = self.run_cli(*command)
                self.assertEqual(code, 0, (command, err))
            text = (self.state_dir / "t.json").read_text(encoding="utf-8")
            saved.append(re.sub(r"\d{4}-\d\d-\d\dT[^\"]+", "TIME", text))
        self.assertEqual(saved[0], saved[1])

        for args in (("check", "t", "b2/x", "--outcome", "pass"), ("init", "u", *course, "--goal", "b2/x:g")):
            code, _, err = self.run_cli(*args)
            self.assertEqual(code, 1)
            self.assertIn("Unknown subskill 'b2/x'. Available: ['x', 'y'", err)

        # Invalid branch/id in init never silently resolves onto an existing branch-id skill.
        code, _, err = self.run_cli(
            "init", "collision", "--topic", "T", "--mode", "exact",
            "--branch", "b1:One", "--branch", "b2:Two",
            "--subskill", "b1/b1-x:Own", "--subskill", "b2/x:X",
            "--goal", "b1/x:wrong branch goal",
        )
        self.assertEqual(code, 1)
        self.assertIn("Unknown subskill 'b1/x'", err)
        self.assertFalse((self.state_dir / "collision.json").exists())

        # Names with spaces work in every flag, as they do without branches.
        code, _, err = self.run_cli(
            "init", "w", "--topic", "T", "--mode", "exact", "--branch", "Core Types:Core",
            "--subskill", "Core Types/HM Inference:HM", "--goal", "Core Types/HM Inference:derive types",
        )
        self.assertEqual(code, 0, err)

        # 'b1/x' is x in b1, also when another skill is called b1-x.
        self.assertEqual(self.run_cli("init", "v", *course, "--subskill", "b1/b1-x:Own", "--goal", "b1/x:g")[0], 0)
        self.assertEqual(self.run_cli("subskill", "add", "v", "b2/new", "New")[0], 0)
        # Unknown branch prefixes and conflicting --branch flags are rejected instead of flattened.
        code, _, err = self.run_cli("subskill", "add", "v", "b9/bad", "Bad")
        self.assertEqual(code, 1)
        self.assertIn("Unknown branch 'b9'", err)
        code, _, err = self.run_cli("subskill", "add", "v", "b1/foo", "Foo", "--branch", "b2")
        self.assertEqual(code, 1)
        self.assertIn("Conflicting branches", err)
        skills = json.loads((self.state_dir / "v.json").read_text(encoding="utf-8"))["subskills"]
        self.assertEqual([s["id"] for s in skills if s["description"]], ["x"])
        self.assertEqual([s["id"] for s in skills if s["branch"] == "b2"], ["w", "new"])

    def test_codex_snapshot_shares_widget_without_relinking(self) -> None:
        topic = "Music </script> & __STATE_JSON__"
        code, _, err = self.run_cli(
            "init", "music", "--topic", topic, "--mode", "exact",
            "--branch", "b1:Fundamentals", "--branch", "b2:Harmony",
            "--subskill", "b1/pitch:Pitch", "--subskill", "b2/chords:Triads",
            "--prereq", "chords:pitch",
        )
        self.assertEqual(code, 0, err)
        linked = self.state_dir / "antigravity.html"
        linked.touch()
        self.assertEqual(self.run_cli("graph", "music", "--link", str(linked))[0], 0)
        session = self.state_dir / "music.json"
        original = session.read_bytes()
        document = linked.read_text(encoding="utf-8")

        out = self.state_dir / "thread" / "music.html"
        code, _, err = self.run_cli("graph", "music", "--codex", str(out))
        self.assertEqual(code, 0, err)
        fragment = out.read_text(encoding="utf-8")
        for token in ("<!doctype", "<html", "<head>", "<body", "<script src=", "gstatic.com"):
            self.assertNotIn(token, fragment.lower())
        self.assertEqual(fragment.count("</script>"), 1)
        self.assertIn('<svg id="dag"', fragment)
        # Same markup, layout, event handlers, animations and initial progress.
        start = '<div id="graph-shell"'
        self.assertEqual(fragment[fragment.index(start):].strip(),
                         document[document.index(start):document.index("</body>")].strip())
        graph = json.loads(fragment.split("const GRAPH = ", 1)[1].split(";\n", 1)[0])
        self.assertEqual(graph["topic"], topic)
        self.assertEqual(graph["nodes"][1]["prereqs"], ["pitch"])
        self.assertEqual(self.run_cli("graph", "music", "--codex", str(linked))[0], 1)
        self.assertEqual(self.run_cli("graph", "music", "--codex", str(session))[0], 1)
        self.assertEqual(session.read_bytes(), original)
        self.assertEqual(linked.read_text(encoding="utf-8"), document)

    def test_claude_snapshot_is_self_contained_page_around_codex_widget(self) -> None:
        code, _, err = self.run_cli(
            "init", "claude", "--topic", "Claude </title> & Co", "--mode", "exact",
            "--subskill", "a:First", "--subskill", "b:Second", "--prereq", "b:a",
        )
        self.assertEqual(code, 0, err)
        linked = self.state_dir / "antigravity.html"
        linked.touch()
        self.assertEqual(self.run_cli("graph", "claude", "--link", str(linked))[0], 0)
        session = self.state_dir / "claude.json"
        original = session.read_bytes()

        out = self.state_dir / "claude-skills.html"
        code, _, err = self.run_cli("graph", "claude", "--claude", str(out))
        self.assertEqual(code, 0, err)
        page = out.read_text(encoding="utf-8")
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertIn("<title>Knowledge Graph — Claude &lt;/title&gt; &amp; Co</title>", page)
        for token in ("<script src=", "gstatic.com"):
            self.assertNotIn(token, page.lower())
        for token in ("--foreground:", "--popover:", "--primary-foreground:"):
            self.assertIn(token, page)
        # The app preview always reports a light scheme, so the page bundles both themes
        # with an in-page toggle, starting dark unless --theme is passed.
        self.assertIn('<html lang="en" class="dark">', page)
        self.assertIn("html.dark,html.dark body{color-scheme:dark;--background:#0f1117;", page)
        self.assertIn("html.light,html.light body{color-scheme:light;--background:#f8fafc;", page)
        self.assertIn("ctx-toggle-theme", page)
        self.assertIn("if (false) {", page)
        self.assertNotIn("prefers-color-scheme", page.split("</head>", 1)[0])
        light = self.run_cli("graph", "claude", "--claude", "-", "--theme", "light")[1]
        self.assertIn('<html lang="en" class="light">', light)
        self.assertIn("html.dark,html.dark body{color-scheme:dark;--background:#0f1117;", light)
        self.assertIn("html.light,html.light body{color-scheme:light;--background:#f8fafc;", light)
        self.assertIn("if (true) {", light)
        self.assertEqual(self.run_cli("graph", "claude", "--codex", "-", "--theme", "light")[0], 1)
        # The body is exactly the Codex fragment, so both hosts share one widget.
        fragment = self.run_cli("graph", "claude", "--codex", "-")[1].strip()
        self.assertNotIn("ctx-toggle-theme", fragment)
        self.assertEqual(page.split("<body>\n", 1)[1].split("\n</body>", 1)[0].strip(), fragment)
        self.assertEqual(self.run_cli("graph", "claude", "--claude", str(linked))[0], 1)
        self.assertEqual(self.run_cli("graph", "claude", "--claude", str(self.state_dir / "x.htm"))[0], 1)
        self.assertEqual(session.read_bytes(), original)

    def test_graph_focus_is_static_but_level_ups_still_animate(self) -> None:
        self.init_course()
        for host in ("--html", "--codex", "--claude"):
            with self.subTest(host=host):
                code, page, err = self.run_cli("graph", "course", host, "-")
                self.assertEqual(code, 0, err)
                for token in ("infinite", "pulseBorder", "pulseGlow"):
                    self.assertNotIn(token, page)
                self.assertIn(".focus-ring{stroke-opacity:1;}", page)
                self.assertIn(".focus-glow{stroke-opacity:0.35;}", page)
                self.assertNotRegex(page, r"\.focus-(?:ring|glow)\{[^}]*\banimation:")
                self.assertIn("@keyframes lvlRipple{", page)
                self.assertIn("animation:lvlRipple ", page)

    def test_two_misses_print_an_explain_command_that_works(self) -> None:
        import shlex

        self.run_cli("init", "t", "--topic", "T", "--mode", "exact", "--subskill", "x:X", "--subskill", "y:Y")
        self.run_cli("place", "t", "x=1", "y=1", "--focus", "y")  # also for a skill that is not the current one
        for number in (1, 2):
            _, out, _ = self.run_cli("check", "t", "x", "--outcome", "fail", "--kind", "apply", "--question", f"q{number}")
        self.assertIn("save it with ./tutor ", out)
        command = out.split("save it with ./tutor ")[1].split("), then")[0]
        code, out, err = self.run_cli(*shlex.split(command))
        self.assertEqual(code, 0, err)
        self.assertNotIn("misses in a row", out)

    def test_snapshots_carry_promotion_time_so_the_widget_expires_the_pulse(self) -> None:
        def run(*args: str) -> str:
            code, out, err = self.run_cli(*args)
            self.assertEqual(code, 0, err)
            return out

        run("init", "pulse", "--topic", "Pulse", "--mode", "exact",
            "--subskill", "a:First", "--subskill", "b:Second", "--prereq", "b:a")
        for i in range(3):
            run("diagnostic-q", "pulse", "a", "--outcome", "pass", "--summary", f"probe {i}")
        run("place", "pulse", "a=2", "b=0", "--focus", "a")
        for kind in ("explain", "apply"):
            run("check", "pulse", "a", "--outcome", "pass", "--kind", kind, "--recall", "unprompted")
        run("promote", "pulse", "a", "--reason", "Earned L3")
        run("focus", "pulse", "b")
        path = self.state_dir / "pulse.json"
        original = path.read_bytes()
        # No flag needed: every snapshot ships the pulse with its promotion time, and the
        # widget plays it only while fresh (and pins the promoted card only then).
        for host in ("--codex", "--claude"):
            snapshot = run("graph", "pulse", host, "-")
            self.assertIn('"p":"b","f":"b"', snapshot)
            self.assertIn('"u":["a",2,3,["b"]]', snapshot)
            promoted_at = int(snapshot.split('"t":', 1)[1].split("}", 1)[0])
            self.assertLess(abs(time.time() - promoted_at), 60)
            self.assertIn("LEVEL_UP_FRESH_SECONDS", snapshot)
        self.assertEqual(path.read_bytes(), original)

        # Promotions saved before timestamps existed never replay.
        data = json.loads(original)
        del data["last_promotion"]["at"]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertNotIn('"u":', run("graph", "pulse", "--codex", "-"))

    def test_graph_artifact_link_and_auto_sync(self) -> None:
        code, _, _ = self.run_cli(
            "init",
            "autosync-demo",
            "--topic",
            "Auto Sync Demo",
            "--mode",
            "open",
            "--subskill",
            "s1:First Skill|First",
            "--subskill",
            "s2:Second Skill|Second",
        )
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli("prereq", "add", "autosync-demo", "s2", "s1")
        self.assertEqual(code, 0)

        artifact = self.state_dir / "autosync-graph.html"
        code, _, _ = self.run_cli("graph", "autosync-demo", "--html", str(artifact))
        self.assertEqual(code, 0)

        # Link artifact to session
        code, out, _ = self.run_cli("graph", "autosync-demo", "--link", str(artifact))
        self.assertEqual(code, 0)
        self.assertIn("Linked and synced", out)

        # Complete diagnostic + place -> artifact STATE auto-updates on save
        for i in range(3):
            self.run_cli("diagnostic-q", "autosync-demo", "s1", "--outcome", "pass", "--summary", f"probe {i}")
        code, _, _ = self.run_cli("place", "autosync-demo", "s1=1", "s2=0", "--focus", "s1")
        self.assertEqual(code, 0)
        html_after_place = artifact.read_text(encoding="utf-8")
        self.assertIn('"f":"s1"', html_after_place)
        self.assertIn('"s1":[1,"frontier"]', html_after_place)

        # Earn promotion 1 -> 2 -> artifact STATE auto-updates with Level Up! payload
        self.run_cli("check", "autosync-demo", "s1", "--outcome", "pass", "--kind", "explain", "--recall", "unprompted")
        self.run_cli("check", "autosync-demo", "s1", "--outcome", "pass", "--kind", "apply", "--recall", "unprompted")
        code, _, _ = self.run_cli("promote", "autosync-demo", "s1", "--reason", "Earned L2")
        self.assertEqual(code, 0)
        html_after_promo = artifact.read_text(encoding="utf-8")
        self.assertIn('"u":["s1",1,2]', html_after_promo)

        # Add a new subskill -> topology change auto-regenerates GRAPH too
        code, _, _ = self.run_cli("subskill", "add", "autosync-demo", "s3", "Third Skill")
        self.assertEqual(code, 0)
        html_after_add = artifact.read_text(encoding="utf-8")
        self.assertIn('"id":"s3"', html_after_add)

        # --sync repairs a linked file that was overwritten with another course's graph
        self.run_cli("init", "other", "--topic", "Other", "--mode", "exact", "--subskill", "zz:Zed")
        self.run_cli("graph", "other", "--html", str(artifact))
        self.assertIn('"id":"zz"', artifact.read_text(encoding="utf-8"))
        (self.state_dir / "other.json").unlink()
        self.run_cli("graph", "autosync-demo", "--sync")
        self.assertIn('"id":"s3"', artifact.read_text(encoding="utf-8"))

        # Plain --sync ('show progress') and focus changes clear the one-shot level-up pulse
        code, _, _ = self.run_cli("graph", "autosync-demo", "--sync")
        self.assertEqual(code, 0)
        self.assertNotIn('"u":', artifact.read_text(encoding="utf-8"))

        # Re-promote s1 (2 -> 3) then switch focus on the same turn -> preserves level-up/unlock pulse
        self.run_cli("check", "autosync-demo", "s1", "--outcome", "pass", "--kind", "explain", "--recall", "unprompted")
        self.run_cli("check", "autosync-demo", "s1", "--outcome", "pass", "--kind", "apply", "--recall", "unprompted")
        self.assertEqual(self.run_cli("promote", "autosync-demo", "s1", "--reason", "Earned L3")[0], 0)
        self.assertIn('"u":["s1",2,3,["s2"]]', artifact.read_text(encoding="utf-8"))
        self.assertEqual(self.run_cli("focus", "autosync-demo", "s2")[0], 0)
        html_after_focus = artifact.read_text(encoding="utf-8")
        self.assertIn('"f":"s2"', html_after_focus)
        self.assertIn('"u":["s1",2,3,["s2"]]', html_after_focus)
        # Subsequent turn or --sync clears the one-shot pulse
        self.assertEqual(self.run_cli("graph", "autosync-demo", "--sync")[0], 0)
        self.assertNotIn('"u":', artifact.read_text(encoding="utf-8"))

        code, out, _ = self.run_cli("graph", "autosync-demo", "--unlink")
        self.assertEqual(code, 0)
        self.assertIn("Unlinked", out)

        # Cross-session learner profile digest
        code, prof_txt, _ = self.run_cli("profile")
        self.assertEqual(code, 0)
        self.assertIn("Learner Cross-Session Profile", prof_txt)
        self.assertIn("autosync-demo", prof_txt)
        self.assertIn("s1", prof_txt)
        self.assertIn("3/5", prof_txt)

        code, prof_json, _ = self.run_cli("profile", "--json", "--exclude", "autosync-demo")
        self.assertEqual(code, 0)
        self.assertIn('"course_count": 0', prof_json)

    def test_linked_graph_from_an_older_version_is_current_after_one_save(self) -> None:
        self.run_cli("init", "old", "--topic", "Old", "--mode", "exact", "--subskill", "a:First")
        linked = self.state_dir / "old-graph.html"
        linked.touch()
        self.assertEqual(self.run_cli("graph", "old", "--link", str(linked))[0], 0)
        current = linked.read_bytes()
        old_code = current.replace(b"</head>", b'<script src="https://old.invalid/x.js"></script></head>')
        for stale in (old_code, b"\xff" + current):  # the second is not valid UTF-8
            linked.write_bytes(stale)
            code, _, err = self.run_cli("subskill", "goal", "old", "a", "Predict it")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(linked.read_bytes(), current)

        # A save that changes nothing on the page leaves the file alone, so an app showing it does not reload.
        before = linked.stat().st_ino
        self.assertEqual(self.run_cli("subskill", "goal", "old", "a", "Explain it")[0], 0)
        self.assertEqual(linked.stat().st_ino, before)

    def test_one_shot_batch_init_place_check_and_verbose_resume(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        artifact = self.state_dir / "oneshot-graph.html"
        artifact.write_text("<!-- placeholder -->", encoding="utf-8")

        # 1-call init with prereqs, facets, encompass weights, and auto-printed diagnostic NEXT
        code, init_out, _ = self.run_cli(
            "init",
            "oneshot",
            "--topic",
            "One Shot Course",
            "--mode",
            "exact",
            "--subskill",
            "s1:Foundations|Base",
            "--subskill",
            "s2:Applications|Apps",
            "--prereq",
            "s2:s1",
            "--encompass",
            "s2:s1:0.8",
            "--facet",
            "s1:f1:Core definition",
            "--facet",
            "s1:f2:Edge cases",
        )
        self.assertEqual(code, 0)
        self.assertIn("Prereqs: 1 | Encompass: 1 | Facets: 2", init_out)
        self.assertIn("ACTION: DIAGNOSTIC_QUESTION", init_out)

        # diagnostic-q with inline --add-mc
        for i in range(3):
            args = [
                "diagnostic-q",
                "oneshot",
                "s1",
                "--outcome",
                "fail" if i == 0 else "pass",
                "--summary",
                f"probe {i}",
            ]
            if i == 0:
                args.extend(["--add-mc", "Confused sign convention"])
            code, dq_out, _ = self.run_cli(*args)
            self.assertEqual(code, 0)
            if i == 0:
                self.assertIn("mc-001", dq_out)

        # place with --link writes full HTML graph AND prints teaching ACTION
        code, place_out, _ = self.run_cli("place", "oneshot", "s1=1", "s2=0", "--focus", "s1", "--link", str(artifact))
        self.assertEqual(code, 0)
        self.assertIn("Linked and synced interactive knowledge graph", place_out)
        self.assertIn("ACTION: TEACH_FOCUS", place_out)
        self.assertIn("f1: Core definition", place_out)
        self.assertIn("const GRAPH =", artifact.read_text(encoding="utf-8"))

        # check with --resolve-mc & --add-mc prints next ACTION automatically
        code, chk_out, _ = self.run_cli(
            "check",
            "oneshot",
            "s1",
            "--outcome",
            "pass",
            "--kind",
            "explain",
            "--recall",
            "unprompted",
            "--facet",
            "f1",
            "--resolve-mc",
            "mc-001",
            "--add-mc",
            "Minor boundary slip",
            "--note",
            "Fixed sign convention cleanly",
        )
        self.assertEqual(code, 0)
        self.assertIn("resolved mc-001", chk_out)
        self.assertIn("misconception mc-002", chk_out)
        self.assertIn("ACTION: TEACH_FOCUS", chk_out)

        # 1-call resume via map --verbose includes recent checks AND next ACTION
        code, verb_out, _ = self.run_cli("map", "oneshot", "--verbose")
        self.assertEqual(code, 0)
        self.assertIn("Recent Checks (last 1):", verb_out)
        self.assertIn("Fixed sign convention cleanly", verb_out)
        self.assertIn("ACTION: TEACH_FOCUS", verb_out)

    def test_resume_diagnostic_uses_only_active_branch_probes(self) -> None:
        code, _, err = self.run_cli(
            "init", "course", "--topic", "Course", "--mode", "exact",
            "--subskill", "left/a:First", "--subskill", "right/b:Second",
        )
        self.assertEqual(code, 0, err)
        self.run_cli("diagnostic-q", "course", "a", "--outcome", "pass", "--summary", "old branch")
        self.run_cli("branch", "course", "right")
        self.run_cli("diagnostic-q", "course", "b", "--outcome", "partial", "--summary", "current probe")
        code, out, err = self.run_cli("resume", "course")
        self.assertEqual(code, 0, err)
        self.assertIn("b (Second)", out)
        self.assertIn("current probe", out)
        self.assertNotIn("old branch", out)
        self.assertIn("ACTION: DIAGNOSTIC_QUESTION", out)
        code, verbose, err = self.run_cli("map", "course", "--verbose")
        self.assertEqual(code, 0, err)
        self.assertIn("current probe", verbose)
        self.assertNotIn("old branch", verbose)
        self.assertNotIn("current probe", self.run_cli("map", "course")[1])

    def test_placement_cannot_reset_teaching_or_another_branch(self) -> None:
        self.run_cli("init", "demo", "--topic", "Demo", "--mode", "exact",
                     "--subskill", "left/a:A", "--subskill", "right/b:B")
        self.run_cli("place", "demo", "a=1")
        self.run_cli("check", "demo", "a", "--outcome", "pass")
        path = self.state_dir / "demo.json"
        before = path.read_bytes()
        self.assertEqual(self.run_cli("place", "demo", "a=5")[0], 1)
        self.assertEqual(path.read_bytes(), before)
        self.run_cli("branch", "demo", "right")
        before = path.read_bytes()
        self.assertEqual(self.run_cli("place", "demo", "b=2", "a=5")[0], 1)
        self.assertEqual(self.run_cli("place", "demo", "b=2", "--focus", "a")[0], 1)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.run_cli("place", "demo", "b=2")[0], 0)

    def test_final_attempts_survive_branch_switches_and_require_separate_integrative(self) -> None:
        def run(command, *args):
            code, out, err = self.run_cli(command, "demo", *args)
            self.assertEqual(code, 0, err)
            return out

        def state():
            return json.loads((self.state_dir / "demo.json").read_text())

        run("init", "--topic", "Demo", "--mode", "exact",
            "--subskill", "left/a:A", "--subskill", "left/b:B", "--subskill", "right/c:C")
        run("place", "a=3", "b=3")
        self.set_level("demo", "a", "b")
        run("final-start")
        run("check", "a", "--outcome", "pass")
        self.assertEqual(self.run_cli("check", "demo", "c", "--outcome", "pass", "--kind", "integrative")[0], 1)
        run("check", "b", "--outcome", "pass", "--kind", "integrative")
        left = state()["final_assessment"]
        self.assertEqual(left["passed_subskills"], ["a"])
        self.assertTrue(left["integrative_passed"])
        self.assertEqual(state()["phase"], "final_assessment")

        run("branch", "right")
        self.assertFalse(state()["final_assessment"]["active"])
        run("place", "c=3")
        self.set_level("demo", "c")
        run("final-start")
        run("check", "c", "--outcome", "pass")
        right = state()["final_assessment"]
        run("branch", "left")
        self.assertEqual(state()["phase"], "final_assessment")
        self.assertEqual(state()["final_assessment"], left)
        run("final-start")
        self.assertEqual(state()["final_assessment"], left)
        run("check", "b", "--outcome", "pass")
        self.assertEqual(state()["phase"], "completed")
        run("branch", "right")
        self.assertEqual(state()["final_assessment"], right)
        run("check", "c", "--outcome", "pass", "--kind", "integrative")
        self.assertEqual(state()["completed_branches"], ["left", "right"])

        run("check", "c", "--outcome", "partial", "--review")
        self.assertEqual(state()["phase"], "completed")
        run("check", "c", "--outcome", "fail", "--review")
        self.assertEqual(state()["phase"], "teaching")
        self.assertEqual(state()["completed_branches"], ["left"])
        self.assertEqual(state()["current_focus"], "c")
        run("branch", "left")
        self.assertEqual(state()["phase"], "completed")
        run("branch", "right")
        self.assertEqual(state()["phase"], "teaching")

    def test_graph_writes_cannot_replace_sessions_or_aliases(self) -> None:
        self.run_cli("init", "safe", "--topic", "Demo", "--mode", "exact", "--subskill", "a:A")
        session = self.state_dir / "safe.json"
        original = session.read_bytes()
        alias = self.state_dir / "alias.html"
        alias.symlink_to(session)
        hardlink = self.state_dir / "hardlink.html"
        hardlink.hardlink_to(session)
        for target in (session, alias, hardlink):
            for action in ("--html", "--sync", "--link", "--codex", "--claude"):
                with self.subTest(action=action, target=target):
                    code, _, _ = self.run_cli("graph", "safe", action, str(target))
                    self.assertEqual(code, 1)
                    self.assertEqual(session.read_bytes(), original)
        self.assertEqual(self.run_cli("place", "safe", "a=2", "--link", str(session))[0], 1)
        self.assertEqual(self.run_cli("init", "new", "--topic", "Demo", "--mode", "exact",
                                     "--subskill", "b:B", "--link", str(session))[0], 1)
        self.assertFalse((self.state_dir / "new.json").exists())
        self.assertEqual(session.read_bytes(), original)

    def test_resume_is_read_only_and_includes_the_full_current_action(self) -> None:
        self.run_cli(
            "init", "course", "--topic", "Course", "--mode", "exact",
            "--subskill", "a:Foundations", "--subskill", "b:Applications",
            "--facet", "a:definition:Core definition", "--facet", "a:limits:Boundary cases",
        )
        self.run_cli("place", "course", "a=2", "b=1", "--focus", "a")
        for i in range(5):
            code, _, err = self.run_cli(
                "check", "course", "a", "--outcome", "pass", "--facet", "definition", "--note", f"example {i}",
            )
            self.assertEqual(code, 0, err)
        self.run_cli("explain", "course", "a", "--reason", "new_material", "--note", "An exception")
        path = self.state_dir / "course.json"
        original = path.read_bytes()
        code, out, err = self.run_cli("resume", "course")
        self.assertEqual(code, 0, err)
        self.assertEqual(path.read_bytes(), original)
        self.assertIn("Covered: definition", out)
        self.assertIn("Boundary cases", out)
        self.assertIn("Explained t6", out)
        self.assertIn("passes since level change: 5", out)
        self.assertNotIn("example 0", out)
        self.assertIn("example 1", out)
        self.assertIn("example 4", out)
        self.assertEqual(out.count("ACTION:"), 1)
        self.assertTrue(out.endswith(self.run_cli("next", "course")[1]))
        verbose = self.run_cli("map", "course", "--verbose")[1]
        self.assertIn("example 0", verbose)
        self.assertLess(len(out), len(verbose))
        self.assertNotIn("example 4", self.run_cli("map", "course")[1])

    def test_brief_profile_preserves_transfer_context_and_exclusions(self) -> None:
        self.run_cli(
            "init", "course", "--topic", "Course", "--mode", "open",
            "--subskill", "a:Foundations", "--subskill", "b:Applications",
        )
        self.run_cli("place", "course", "a=3", "b=2")
        self.run_cli("thesis", "add", "course", "a", "Prior position")
        self.run_cli("misconception", "add", "course", "b", "Mixed up causes")
        code, out, err = self.run_cli("profile", "--brief")
        self.assertEqual(code, 0, err)
        self.assertIn("Foundations L3", out)
        self.assertIn("Prior position", out)
        self.assertIn("Mixed up causes", out)
        self.assertNotIn("Building", out)
        self.assertIn("Building", self.run_cli("profile")[1])
        self.assertEqual(self.run_cli("profile", "--brief", "--exclude", "course")[1], "No prior sessions found.\n")
        self.assertNotEqual(self.run_cli("profile", "--brief", "--all")[0], 0)

    def test_check_only_deduplicates_requirements_for_the_same_skill(self) -> None:
        self.run_cli(
            "init", "course", "--topic", "Course", "--mode", "exact",
            "--subskill", "a:Foundations", "--subskill", "b:Applications",
        )
        self.run_cli("place", "course", "a=2", "b=2", "--focus", "a")
        code, out, err = self.run_cli("check", "course", "a", "--outcome", "pass")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("1/2 independent passing checks"), 1)
        code, out, err = self.run_cli("check", "course", "b", "--outcome", "pass", "--review")
        self.assertEqual(code, 0, err)
        self.assertIn("Remaining for level 3", out)
        self.assertIn("Focus on 'a'", out)
        self.assertEqual(out.count("1/2 independent passing checks"), 2)

    def test_check_preserves_full_promotion_audit_and_evidence(self) -> None:
        self.run_cli(
            "init", "course", "--topic", "Course", "--mode", "exact", "--target", "5",
            "--subskill", "a:Foundations",
        )
        self.run_cli("place", "course", "a=3")
        self.set_level("course", "a")
        code, out, err = self.run_cli(
            "check", "course", "a", "--outcome", "pass", "--kind", "edge_case", "--question", "Why?", "--answer", "So."
        )
        self.assertEqual(code, 0, err)
        self.assertIn("1 teach_back pass", out)
        code, out, err = self.run_cli("check", "course", "a", "--outcome", "pass", "--kind", "teach_back")
        self.assertEqual(code, 0, err)
        self.assertIn("t2 edge_case(unprompted): Q: Why? | A: So.", out)
        self.assertIn("t3 teach_back(unprompted): nothing saved", out)
        self.assertIn("PRE-PROMOTE AUDIT", out)
        self.assertIn("Across ALL checks on 'a'", out)
        self.assertIn("without you filling in missing terms", out)
        self.assertIn("glossing over 'I forget / not sure'", out)
        self.assertIn("or rushing to advance the story", out)
        self.assertNotIn("LEVEL UP", out)

    def test_other_commands_do_not_load_the_network_modules(self) -> None:
        import subprocess
        import sys

        tutor = Path(__file__).resolve().parent.parent / "tutor"
        with tempfile.TemporaryDirectory() as state:
            run = subprocess.run(
                [sys.executable, "-X", "importtime", str(tutor), "--state-dir", state, "list"],
                capture_output=True, text=True, check=True,
            )
        loaded = {line.rsplit("|", 1)[-1].strip() for line in run.stderr.splitlines()}
        self.assertIn("tutor_engine.cli", loaded)
        self.assertFalse(loaded & {"tutor_engine.media", "urllib.request", "http.client", "ssl", "email"})

    def test_compiled_modules_go_to_the_project_when_their_folder_is_blocked(self) -> None:
        import os
        import shutil
        import subprocess
        import sys

        source = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "my project"
            shutil.copytree(source / "tutor_engine", project / "tutor_engine", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(source / "tutor", project)
            open_folder, blocked = Path(tmp) / "open", Path(tmp) / "blocked"
            open_folder.mkdir()
            blocked.mkdir()
            blocked.chmod(0o555)
            if os.access(blocked, os.W_OK):
                self.skipTest("this account can write to a read-only folder")

            def compiled_after_run(prefix: Path) -> bool:
                env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
                env["PYTHONPYCACHEPREFIX"] = str(prefix)
                command = [sys.executable, str(project / "tutor"), "--state-dir", str(Path(tmp) / "state"), "list"]
                subprocess.run(command, env=env, capture_output=True, check=True)
                return any((project / "__pycache__").rglob("cli.*.pyc"))

            # A folder that is only missing is fine: Python creates it.
            self.assertFalse(compiled_after_run(open_folder / "missing"))
            self.assertTrue(any(open_folder.rglob("cli.*.pyc")))
            self.assertTrue(compiled_after_run(blocked / "missing"))
            shutil.rmtree(project / "__pycache__")
            self.assertTrue(compiled_after_run(blocked))

            # Unsearchable, opaque (EACCES/EPERM), regular-file, and dangling-symlink paths must also fall back.
            no_exec = Path(tmp) / "no_exec"
            opaque = Path(tmp) / "opaque"
            reg_file = Path(tmp) / "reg_file"
            dangling = Path(tmp) / "dangling"
            no_exec.mkdir(mode=0o600)
            opaque.mkdir(mode=0o000)
            reg_file.write_text("", encoding="utf-8")
            reg_file.chmod(0o755)
            dangling.symlink_to(Path(tmp) / "does-not-exist")
            try:
                for bad in (no_exec, opaque / "child", reg_file, dangling, dangling / "child"):
                    shutil.rmtree(project / "__pycache__", ignore_errors=True)
                    self.assertTrue(compiled_after_run(bad), f"expected fallback for {bad.name}")
            finally:
                no_exec.chmod(0o700)
                opaque.chmod(0o700)

    def test_media_wikimedia_search_formatting(self) -> None:
        fake_api = {
            "query": {
                "pages": {
                    "1": {
                        "index": 1,
                        "title": "File:Roman republic, territory 44 BC.svg",
                        "imageinfo": [
                            {
                                "mime": "image/svg+xml",
                                "thumburl": "https://thumb.wikimedia.org/test/1280px-Roman.png?utm_source=commons",
                                "thumbwidth": 1280,
                                "thumbheight": 960,
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Roman.svg",
                                "extmetadata": {
                                    "ImageDescription": {"value": "Territory in <i>44 BC</i>."},
                                    "LicenseShortName": {"value": "CC BY-SA 3.0"},
                                },
                            }
                        ],
                    },
                    "2": {
                        "index": 2,
                        "title": "File:Audio.ogg",
                        "imageinfo": [{"mime": "application/ogg", "url": "https://upload.wikimedia.org/a.ogg"}],
                    },
                }
            }
        }

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(fake_api).encode("utf-8")

        with patch("tutor_engine.media.urllib.request.urlopen", return_value=_FakeResp()):
            code, out, _ = self.run_cli("media", "Roman Republic 44 BC")
            self.assertEqual(code, 0)
            self.assertIn("Roman republic, territory 44 BC.svg", out)
            self.assertIn("https://thumb.wikimedia.org/test/1280px-Roman.png", out)
            self.assertNotIn("utm_source", out)
            self.assertIn("Territory in 44 BC.", out)
            self.assertNotIn("Audio.ogg", out)

    def media_answers(self, *answers):
        """Let each request get the next answer: bytes, an exception, or a function that returns the bytes."""
        queue = list(answers)
        self.media_requests = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                answer = queue.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer() if callable(answer) else answer

        return patch("tutor_engine.media.urllib.request.urlopen", side_effect=lambda req, **kw: self.media_requests.append(req) or _Resp())

    MEDIA_FOUND = json.dumps(
        {"query": {"pages": {"1": {"title": "File:A.png", "imageinfo": [{"mime": "image/png", "url": "https://upload.wikimedia.org/a.png"}]}}}}
    ).encode("utf-8")

    def test_media_failures_say_what_happened(self) -> None:
        busy = {"error": {"code": "cirrussearch-too-busy-error", "info": "Search is currently too busy."}}
        packed = gzip.compress(self.MEDIA_FOUND)
        cases = [
            (json.dumps(busy).encode("utf-8"), "Search is currently too busy"),
            (b'{"error": "busy"}', "Wikimedia: busy"),
            (b'{"error": {"info": 503}}', "Wikimedia: 503"),
            (b"null", "could not be read"),
            (b'["error"]', "could not be read"),
            (b'{"query": []}', "could not be read"),
            (b'{"query": {"pages": []}}', "could not be read"),
            (b'{"query": {"pages": null}}', "could not be read"),
            (http.client.IncompleteRead(b"half", 4), "dropped"),
            (ConnectionResetError(54, "reset"), "dropped"),
            (socket.timeout("timed out"), "No complete answer"),
            (urllib.error.URLError(socket.timeout("timed out")), "No complete answer"),
            (TimeoutError(60, "Operation timed out"), "No complete answer"),
            (b"<html>Please sign in</html>", "could not be read"),
            (packed[:-20], "could not be read"),
            (packed[:15] + b"\xff\xff\xff\xff" + packed[19:], "could not be read"),
        ]
        for answer, expected in cases:
            with self.subTest(answer=answer), self.media_answers(answer):
                code, out, err = self.run_cli("media", "map")
                self.assertEqual((code, out), (1, ""))
                self.assertIn(expected, err)
                self.assertEqual(len(err.splitlines()), 1)

    def test_media_time_limit_covers_the_whole_request(self) -> None:
        # A server that trickles bytes never trips a socket timeout, and neither does a stuck name lookup.
        release = threading.Event()
        self.addCleanup(release.set)

        def trickle() -> bytes:
            release.wait(3)
            return self.MEDIA_FOUND

        with self.media_answers(trickle), self.assertRaisesRegex(OSError, "No complete answer"):
            search_wikimedia("map", timeout=0.1)

    def test_media_accepts_gzip_and_failed_downloads_leave_no_trace(self) -> None:
        packed = gzip.compress(self.MEDIA_FOUND[:40]) + gzip.compress(self.MEDIA_FOUND[40:])
        half = http.client.IncompleteRead(b"half", 4)
        folder = Path(self.tmp.name) / "new"
        target = folder / "a.png"
        with self.media_answers(packed, half, packed, b"picture", packed, half):
            self.assertEqual(self.run_cli("media", "map", "--download", str(target))[0], 1)
            self.assertEqual(self.media_requests[0].get_header("Accept-encoding"), "gzip")
            self.assertFalse(folder.exists())
            self.assertEqual(self.run_cli("media", "map", "--download", str(target))[0], 0)
            self.assertEqual(self.run_cli("media", "map", "--download", str(target))[0], 1)
        self.assertEqual(target.read_bytes(), b"picture")
        self.assertEqual(list(folder.iterdir()), [target])

    def test_init_branch_validation_and_focus_branch_guard(self) -> None:
        # Mixing branched and unbranched subskills is rejected
        code, _, err = self.run_cli(
            "init", "mixed", "--topic", "Mixed", "--mode", "exact",
            "--branch", "b1:Branch One", "--subskill", "b1/a:First", "--subskill", "orphan:Second",
        )
        self.assertEqual(code, 1)
        self.assertIn("mix", err.lower())

        # --active-branch is sanitized to match branch slugs
        code, _, err = self.run_cli(
            "init", "clean-branch", "--topic", "Clean", "--mode", "exact",
            "--branch", "b1:Branch One", "--branch", "b2:Branch Two",
            "--active-branch", "B2",
            "--subskill", "b1/a:First", "--subskill", "b2/b:Second",
        )
        self.assertEqual(code, 0, err)
        self.run_cli("place", "clean-branch", "b=1")

        # Focusing a subskill in an inactive branch is rejected
        code, _, err = self.run_cli("focus", "clean-branch", "a")
        self.assertEqual(code, 1)
        self.assertIn("outside the active branch", err)

    def test_card_lines_truncation_and_clean_widget_html(self) -> None:
        from tutor_engine.graph_widget import _card_lines

        self.assertEqual(_card_lines("Electromagnetism Basics"), ["Electromagn…", "Basics"])

        self.run_cli(
            "init", "widget", "--topic", "Widget", "--mode", "exact",
            "--subskill", "a:Alpha", "--subskill", "b:Beta", "--prereq", "b:a",
        )
        _, html_doc, err = self.run_cli("graph", "widget", "--html", "-")
        self.assertNotIn("passesBehind", html_doc)
        self.assertNotIn("const fanout", html_doc)
        self.assertNotIn("overall-readout').innerHTML", html_doc)
        self.assertIn("(hoverId || pinnedId) === LEVEL_UP.id", html_doc)
        self.assertIn("const isSpanning = target.col !== src.col + 1;", html_doc)

    def test_browser_graph_opens_offline_and_has_a_rule_for_every_class(self) -> None:
        import re

        self.run_cli("init", "offline", "--topic", "Offline", "--mode", "exact", "--subskill", "a:Alpha")
        page = self.run_cli("graph", "offline", "--html", "-")[1]
        for token in ("src=", "<link", "@import", "url(http", "https:"):
            self.assertNotIn(token, page)

        def styled(css: str) -> set[str]:
            return {re.sub(r"\\(.)", r"\1", name) for name in re.findall(r"\.(-?[a-z](?:[\w-]|\\.)*)", css)}

        # Attributes, then the ways the script sets a class: className, classList and el(..., { class: ... }).
        found = re.findall(r"""class="([^"]+)"|class(?:Name|List\.\w+)?(?: = |: |\()([^,;]+)""", page)
        used = {c for attr, js in found for names in [attr, *re.findall(r"""["']([^"']+)["']""", js)] for c in names.split()}
        _, tailwind, widget = re.findall(r"<style>(.*?)</style>", page, re.S)
        # Equal both ways: a class without a rule does nothing, and a rule without its class is left over.
        # card-body has no style anywhere, and codex-inline gets its own in graph_codex.css.
        self.assertEqual(used - styled(widget) - {"card-body", "codex-inline"}, styled(tailwind))

    def test_embodied_cli_init_toggle_and_promotion_floor(self) -> None:
        code, out, err = self.run_cli(
            "init", "habit", "--topic", "Embodied Habit", "--mode", "open", "--target", "5", "--embodied",
            "--subskill", "a:Core Practice|Practice",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("Embodied: on", out)

        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("[embodied]", out)

        code, _, err = self.run_cli("place", "habit", "a=2")
        self.assertEqual(code, 0, err)
        code, out, _ = self.run_cli("map", "habit", "--verbose")
        self.assertEqual(code, 0)
        self.assertIn("Embodied: on", out)
        self.assertIn("--kind exercise", out)

        # Pure verbal checks cannot promote L2 -> L3 while embodied is on
        self.run_cli("check", "habit", "a", "--outcome", "pass", "--kind", "explain", "--recall", "unprompted")
        self.run_cli("check", "habit", "a", "--outcome", "pass", "--kind", "apply", "--recall", "unprompted")
        code, _, err = self.run_cli("promote", "habit", "a", "--reason", "verbal only")
        self.assertEqual(code, 1)
        self.assertIn("--kind exercise", err)

        # Toggling embodied off and back on persists cleanly
        code, out, _ = self.run_cli("embodied", "habit", "off")
        self.assertEqual(code, 0)
        self.assertIn("'off'", out)
        code, out, _ = self.run_cli("embodied", "habit", "on")
        self.assertEqual(code, 0)
        self.assertIn("'on'", out)

        # Logging a real-world exercise check unlocks L2 -> L3
        self.run_cli("check", "habit", "a", "--outcome", "pass", "--kind", "exercise", "--recall", "unprompted")
        code, out, err = self.run_cli("promote", "habit", "a", "--reason", "Debriefed real field rep")
        self.assertEqual(code, 0, err)
        self.assertIn("promoted 2 -> 3", out)

    def init_course(self, *extra: str) -> str:
        code, out, err = self.run_cli(
            "init", "course", "--topic", "Course", "--mode", "exact",
            "--subskill", "a:Foundations", "--subskill", "b:Applications", *extra,
        )
        self.assertEqual(code, 0, err)
        return out

    def saved(self) -> dict:
        return json.loads((self.state_dir / "course.json").read_text(encoding="utf-8"))

    def test_goals_are_set_at_init_and_later(self) -> None:
        out = self.init_course("--goal", "a:Solve x: by hand", "--destination", "Why does it work?")
        self.assertIn("Tip: no goal yet for b.", out)
        self.assertIn("./tutor subskill goal course", out)
        self.assertEqual(self.saved()["destination"], {"question": "Why does it work?"})
        plain_map = self.run_cli("map", "course")[1]

        self.assertEqual(self.run_cli("subskill", "goal", "course", "b", "Pick the right method")[0], 0)
        self.assertEqual([s["description"] for s in self.saved()["subskills"]],
                         ["Solve x: by hand", "Pick the right method"])
        for args in (("map", "course", "--verbose"), ("resume", "course")):
            out = self.run_cli(*args)[1]
            self.assertIn("Destination: Why does it work? (no first answer yet)", out)
            self.assertIn("Solve x: by hand", out)
            self.assertIn("Pick the right method", out)
        self.assertEqual(self.run_cli("map", "course")[1], plain_map)

        for args in (("nope", "Task"), ("a", " ")):
            self.assertEqual(self.run_cli("subskill", "goal", "course", *args)[0], 1)

    def test_init_goals_on_branches_and_unknown_skills(self) -> None:
        base = ("--topic", "T", "--mode", "exact", "--subskill", "one/a:A", "--subskill", "two/b:B")
        code, out, err = self.run_cli("init", "tree", *base, "--goal", "a:Do A", "--goal", "b:Do B")
        self.assertEqual(code, 0, err)
        self.assertNotIn("no goal yet", out)
        code, _, err = self.run_cli("init", "bad", *base, "--goal", "zzz:Do Z")
        self.assertEqual(code, 1)
        self.assertIn("zzz", err)
        self.assertFalse((self.state_dir / "bad.json").exists())

    def test_destination_keeps_the_first_answer_and_the_latest(self) -> None:
        self.init_course()
        empty_dest = self.run_cli("destination", "course")[1]
        self.assertIn("No destination question yet", empty_dest)
        self.assertIn("--set 'question'", empty_dest)
        self.assertEqual(self.run_cli("destination", "course", "--answer", "hm")[0], 1)
        out = self.run_cli("destination", "course", "--set", "Why does it work?")[1]
        self.assertIn("ACTION:", out)
        out = self.run_cli("destination", "course", "--answer", "No idea")[1]
        self.assertIn("ACTION:", out)
        self.assertIn("(first answer: No idea)", self.run_cli("resume", "course")[1])
        self.assertNotIn("First day", self.run_cli("summary", "course")[1])
        for words in ("Getting there", "Because of X"):
            self.run_cli("destination", "course", "--answer", words)

        path = self.state_dir / "course.json"
        before = path.read_bytes(), path.stat().st_mtime_ns
        with patch("tutor_engine.cli.SessionStore.transaction", side_effect=AssertionError("took the lock")):
            shown = self.run_cli("destination", "course")[1]
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.assertNotIn("ACTION:", shown)
        for out in (shown, self.run_cli("summary", "course")[1]):
            self.assertRegex(
                out, r"Why does it work\?\nFirst answer \(\d{4}-\d\d-\d\d\): No idea\nNow \(\d{4}-\d\d-\d\d\): Because of X\n"
            )

    def test_check_and_probe_save_the_exchange(self) -> None:
        self.init_course()
        long_answer = "word " * 60 + "end"
        reminder = "Reminder: pass --question and --answer"
        for command, log, remark in (("diagnostic-q", "diagnostic_log", "summary"), ("check", "checks", "note")):
            for spelling in ("--note", "--summary"):
                code, out, err = self.run_cli(
                    command, "course", "a", "--outcome", "pass", "--question", f"{command}: What is 2+2? {spelling}",
                    "--answer", long_answer, spelling, "Knew it",
                )
                self.assertEqual(code, 0, err)
                self.assertNotIn(reminder, out)
                self.assertEqual(out.count("ACTION:"), 1)
                entry = self.saved()[log][-1]
                self.assertEqual((entry["question"], entry["answer"], entry[remark]),
                                 (f"{command}: What is 2+2? {spelling}", long_answer, "Knew it"))
            for partial in ((), ("--question", "Only the question")):
                code, out, _ = self.run_cli(command, "course", "a", "--outcome", "pass", *partial)
                self.assertEqual(code, 0)
                self.assertEqual(out.count(reminder), 1)
            if command == "diagnostic-q":
                self.run_cli("place", "course", "a=2", "b=1", "--focus", "a")

        self.assertIn(f"A: {long_answer}\n", self.run_cli("history", "course")[1])
        verbose = self.run_cli("map", "course", "--verbose")[1]
        self.assertIn("What is 2+2?", verbose)
        self.assertNotIn(long_answer, verbose)
        self.assertLessEqual(max(len(x) for x in verbose.splitlines() if x.startswith("      A: ")), 9 + 160)

    def test_start_prints_rules_then_the_right_course(self) -> None:
        code, out, _ = self.run_cli("start")
        self.assertEqual(code, 0)
        for text in ("What a reply looks like", "No sessions yet", "./tutor init <slug>", "--destination"):
            self.assertIn(text, out)
        self.assertNotIn("WHAT THEY ALREADY KNOW", out)

        self.init_course()
        self.run_cli("init", "greek-myths", "--topic", "Greek Gods and Heroes", "--mode", "open", "--subskill", "z:Zeus")
        for words in (["course"], ["Greek", "heroes"], ["greek-myths"]):
            out = self.run_cli("start", *words)[1]
            self.assertIn(f"RESUMING {'course' if words == ['course'] else 'greek-myths'}", out)
            self.assertEqual(out.count("\nACTION:"), 1)
            self.assertNotIn("NEW COURSE", out)
        self.run_cli("init", "earth", "--topic", "Earth", "--mode", "exact", "--subskill", "q:Quakes")
        self.assertIn("No saved course matches 'art'", self.run_cli("start", "art")[1])
        (self.state_dir / "art.json").write_text("{broken")
        code, _, err = self.run_cli("start", "art")
        self.assertEqual(code, 1)
        self.assertIn("./tutor recover art", err)
        for slug, topic in (("one-two", "First"), ("one--two", "Second"), ("c", "C"), ("cpp", "C++"), ("mandarin", "汉语")):
            self.run_cli("init", slug, "--topic", topic, "--mode", "exact", "--subskill", "q:Q")
        for asked, slug in (("one--two", "one--two"), ("C++", "cpp"), ("C", "c"), ("汉语", "mandarin")):
            self.assertIn(f"RESUMING {slug}\n", self.run_cli("start", asked)[1])
        out = self.run_cli("start", "chemistry")[1]
        self.assertIn("No saved course matches 'chemistry'", out)
        self.assertIn("greek-myths", out)
        self.assertIn("NEW COURSE", out)

    def test_start_stays_short_enough_to_be_shown_whole(self) -> None:
        def start() -> str:
            code, out, err = self.run_cli("start")
            self.assertEqual(code, 0)
            self.assertLessEqual(len((out + err).encode()), 30_000)
            self.assertIn("What a reply looks like", out)
            self.assertTrue(out.endswith("how much practising id also practises other-id).\n"))
            return out

        def add(slug: str, topic: str, thesis: str) -> None:
            self.run_cli("init", slug, "--topic", topic, "--mode", "open", "--subskill", "a:Skill")
            self.run_cli("thesis", "add", slug, "a", thesis)

        slugs = [f"course-{i:02d}" for i in range(12)]
        for slug in slugs:
            add(slug, f"汉语 {slug}", f"Position on {slug} " + "😀理由" * 250)
        add("newest", "Newest", "Too long " * 3000)
        (self.state_dir / "broken.json").write_text("{broken")
        listed, known = start().split("SAVED COURSES")[1].split("WHAT THEY ALREADY KNOW")
        order = [line.split()[0] for line in listed.splitlines() if "mode=open" in line]
        self.assertEqual(sorted(order), [*slugs, "newest"])
        order.remove("newest")
        shown = [slug for slug in order if f"Position on {slug} " in known]
        self.assertGreater(len(shown), 3)
        self.assertEqual(shown, order[:len(shown)])
        self.assertNotIn("Too long", known)
        self.assertIn(f"did not fit here: {13 - len(shown)}.", known)

        only = self.run_cli("profile", "--brief", "--only", slugs[0])[1]
        self.assertIn(f"Position on {slugs[0]} ", only)
        self.assertNotIn(slugs[1], only)
        for missing in ("nope", ""):
            self.assertNotEqual(self.run_cli("profile", "--only", missing)[0], 0)

        add("longest", "Long topic " * 2000, "Short")
        listed = start().split("SAVED COURSES")[1]
        self.assertIn("did not fit here: 1. Run './tutor list'", listed)
        self.assertIn("\n  course-00 ", listed)

        for i in range(200):
            (self.state_dir / f"bad{i}.json").write_text("{broken")
        self.assertIn("\n  course-00 ", start())

        # A single course whose resume + action would push `start <course>` over 30 KB hands off to `resume`.
        big_goal = "Derive every case " * 1000
        self.run_cli(
            "init", "deep-logic", "--topic", "Deep Logic", "--mode", "exact",
            "--subskill", "a:Axioms", "--goal", f"a:{big_goal}",
        )
        for query in (("deep-logic",), ("Deep", "Logic")):
            with self.subTest(query=query):
                code, out, err = self.run_cli("start", *query)
                self.assertEqual(code, 0, err)
                self.assertLessEqual(len(out.encode()), 30_000)
                self.assertIn("RESUMING deep-logic\n", out)
                self.assertIn("Run './tutor resume deep-logic' next.", out)
                self.assertNotIn("\nACTION:", out)
        code, resumed, err = self.run_cli("resume", "deep-logic")
        self.assertEqual(code, 0, err)
        self.assertIn(big_goal.strip(), resumed)
        self.assertIn("\nACTION:", resumed)

    def start_in_antigravity(self, *words: str) -> str:
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            code, out, err = self.run_cli("start", *words)
        self.assertEqual(code, 0, err)
        self.assertLessEqual(len((out + err).encode()), 9_500)
        first = out.splitlines()[0]
        self.assertTrue(first.startswith("RULES: before you reply, read all of /"), first)
        self.assertIn("tutor-extensions.md with your file reader", first)
        self.assertNotIn("What a reply looks like", out)
        return out

    def test_start_in_antigravity_points_to_the_rules_and_stays_short(self) -> None:
        for i in range(40):
            slug = f"course-{i:02d}"
            self.run_cli("init", slug, "--topic", f"汉语 {slug}", "--mode", "open", "--subskill", "a:Skill")
            self.run_cli("thesis", "add", slug, "a", f"Position on {slug} " + "😀理由" * 60)
        out = self.start_in_antigravity()
        self.assertIn("Position on course-", out)
        for i in range(100):
            (self.state_dir / f"bad{i}.json").write_text("{broken")
        for words in ((), ("chemistry",)):
            out = self.start_in_antigravity(*words)
            for text in ("SAVED COURSES", "\n  course-", "WHAT THEY ALREADY KNOW", "NEW COURSE", "./tutor init <slug>"):
                self.assertIn(text, out)

    def test_start_course_in_antigravity_resumes_or_hands_off(self) -> None:
        for slug, topic, goal in (
            ("greek-myths", "Greek Gods", "Name the gods"),
            ("deep-logic", "Deep Logic", "Derive every case " * 500),  # resume is ~9.9 KB; action alone fits
        ):
            self.run_cli("init", slug, "--topic", topic, "--mode", "exact", "--subskill", "a:A", "--goal", f"a:{goal}")
        for words in (("greek-myths",), ("gods",)):
            out = self.start_in_antigravity(*words)
            self.assertIn("RESUMING greek-myths\n", out)
            self.assertEqual(out.count("\nACTION:"), 1)
        for words in (("deep-logic",), ("logic",)):
            out = self.start_in_antigravity(*words)
            self.assertIn("RESUMING deep-logic\n", out)
            self.assertIn("run './tutor map deep-logic'", out)
            self.assertNotIn("./tutor resume deep-logic", out)
            self.assertEqual(out.count("\nACTION:"), 1)
        code, mapped, err = self.run_cli("map", "deep-logic")
        self.assertEqual(code, 0, err)
        self.assertLessEqual(len(mapped.encode()), 9_500)

        # When even ACTION itself exceeds 9,500 bytes (e.g. huge goal printed inside TEACH_FOCUS), point to `next`.
        self.run_cli("place", "deep-logic", "a=1")
        out = self.start_in_antigravity("deep-logic")
        self.assertIn("Run './tutor next deep-logic' next.", out)
        self.assertNotIn("\nACTION:", out)

    def test_long_promotion_check_respects_client_output_limit(self) -> None:
        # Non-Antigravity clients keep the full 12 KB evidence budget (e.g. 6 Chinese passes fit in full).
        self.run_cli(
            "init", "policy", "--topic", "政策", "--mode", "open",
            "--subskill", "s0:技能0", "--goal", "s0:" + "法" * 90,
            *sum((["--facet", f"s0:f{i}:" + "政" * 55] for i in range(5)), []),
        )
        self.run_cli("place", "policy", "s0=2")
        for i in range(5):
            self.run_cli("thesis", "add", "policy", "s0", f"论点{i}：" + "理" * 145)
        for i in range(6):
            code, out, err = self.run_cli(
                "check", "policy", "s0", "--outcome", "pass", "--kind", "explain", "--facet", f"f{i % 5}",
                "--question", f"问题{i}：" + "问" * 145, "--answer", f"回答{i}：" + "答" * 145,
            )
            self.assertEqual(code, 0, err)
        self.assertNotIn("older without their text", out)
        self.assertIn("PRE-PROMOTE AUDIT", out)

        # Under Antigravity, the same check shrinks evidence to fit the full stdout (including theses + audit + ACTION) <= 9,500 B.
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            code, agy_out, err = self.run_cli(
                "check", "policy", "s0", "--outcome", "pass", "--kind", "explain", "--facet", "f0",
                "--question", "问题6：" + "问" * 145, "--answer", "回答6：" + "答" * 145,
            )
        self.assertEqual(code, 0, err)
        self.assertLessEqual(len(agy_out.encode()), 9_500)
        for text in ("PROMOTION ELIGIBLE", "older without their text", "PRE-PROMOTE AUDIT", "\nACTION:", "\nLOG WITH:"):
            self.assertIn(text, agy_out)

        # 40 distinct facets under Antigravity also stay <= 9,500 bytes.
        self.init_course()
        self.run_cli("place", "course", "a=2", "b=1", "--focus", "a")
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            for i in range(40):
                self.run_cli("facet", "add", "course", "a", f"f{i}", "One of many")
                code, out, err = self.run_cli(
                    "check", "course", "a", "--outcome", "pass", "--facet", f"f{i}",
                    "--question", f"Question {i}? " + "q" * 160, "--answer", f"Answer {i}. " + "a" * 160,
                )
                self.assertEqual(code, 0, err)
        self.assertLessEqual(len(out.encode()), 9_500)
        for text in ("PROMOTION ELIGIBLE", "(40 checks since level 2)", "PRE-PROMOTE AUDIT", "\nACTION:", "\nLOG WITH:"):
            self.assertIn(text, out)

    def test_next_action_printer_handles_new_and_missing_keys(self) -> None:
        session = Session(slug="s", topic="S", created_at="", updated_at="", mode="exact",
                          subskills=[Subskill(id="a", name="A")])
        plan = {"action": "DONE_FOR_TODAY", "phase": "teaching", "recommendation": "Stop here."}
        base = "ACTION: DONE_FOR_TODAY (phase=teaching, mode=exact)\n"
        for extra, expected in (
            ({}, base + "GUIDANCE: Stop here.\n"),
            ({"goal": "Do A", "reply": ["One question.", "Then stop."], "log_with": "./tutor check s a",
              "open_misconceptions": [{"id": "m1", "description": "Mix-up"}]},
             base + "GOAL: Do A\nGUIDANCE: Stop here.\nOPEN MISCONCEPTIONS:\n  - [m1] Mix-up\n"
             "REPLY:\n  - One question.\n  - Then stop.\nLOG WITH: ./tutor check s a\n"),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                _print_next_action(session, {**plan, **extra})
            self.assertEqual(out.getvalue(), expected)

    def test_final_start_prints_the_shared_action_block(self) -> None:
        self.init_course()
        self.run_cli("place", "course", "a=3", "b=3")
        self.set_level("course", "a", "b")
        code, out, err = self.run_cli("final-start", "course")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.endswith(self.run_cli("next", "course")[1]))

    def test_history_limit_zero_is_empty_and_negative_is_refused(self) -> None:
        self.init_course()
        self.assertEqual(self.run_cli("history", "course"), (0, "No check history yet.\n", ""))
        self.run_cli("place", "course", "a=2", "b=1")
        for question in ("First?", "Second?"):
            self.run_cli("check", "course", "a", "--outcome", "pass", "--question", question)
        self.assertEqual(self.run_cli("history", "course", "--limit", "0"), (0, "", ""))
        latest = self.run_cli("history", "course", "--limit", "1")[1]
        self.assertIn("Second?", latest)
        self.assertNotIn("First?", latest)
        self.assertEqual(self.run_cli("history", "course", "--limit", "-1"),
                         (1, "", "Error: --limit must be 0 or greater.\n"))

    def test_list_and_summary_report_retention(self) -> None:
        self.init_course()
        self.run_cli("place", "course", "a=2", "b=1")
        for _ in range(2):
            self.run_cli("check", "course", "a", "--outcome", "pass")
        for args in (("list",), ("summary", "course")):
            self.assertNotIn("Held from memory", self.run_cli(*args)[1])
        data = self.saved()
        data["checks"][0]["timestamp"] = "2026-01-01T12:00:00+00:00"
        data["checks"][1]["timestamp"] = "2026-01-04T12:00:00+00:00"
        for check in data["checks"]:  # as saved before each check kept its own gap
            del check["rested_days"]
        (self.state_dir / "course.json").write_text(json.dumps(data), encoding="utf-8")
        for args in (("list",), ("summary", "course")):
            self.assertIn("Held from memory: 1 of 1 after 1-6 days.", self.run_cli(*args)[1])


if __name__ == "__main__":
    unittest.main()
