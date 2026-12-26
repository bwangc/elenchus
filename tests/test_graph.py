"""Regression tests for prerequisite traversal and weighted review links."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import embedded_json
from tutor_engine.curriculum import (
    add_subskill,
    remove_prereq,
    remove_subskill,
    select_default_focus,
    set_encompass,
)
from tutor_engine.graph import SkillGraph
from tutor_engine.graph_widget import (
    _card_lines,
    build_graph_state,
    graph_output_path,
    render_interactive_graph_html,
)
from tutor_engine.models import Session, Subskill
from tutor_engine.spaced_review import due_reviews


class TestSkillGraph(unittest.TestCase):
    def setUp(self) -> None:
        self.session = Session(
            slug="test", topic="Test", created_at="", updated_at="", turn=20,
            subskills=[Subskill(sid, sid, level=3) for sid in "abcd"],
        )

    def test_round_only_after_traversing_the_full_path(self) -> None:
        for source, target in [("a", "b"), ("b", "c"), ("c", "d")]:
            set_encompass(self.session, source, target, 0.666)

        self.assertEqual(SkillGraph(self.session).flows("a"), {"b": 0.666, "c": 0.4436, "d": 0.2954})
        self.assertEqual(SkillGraph(self.session).flows("d", reverse=True), {"c": 0.666, "b": 0.4436, "a": 0.2954})
        self.assertNotIn("c", SkillGraph(self.session).flows("a", min_weight=0.4436))
        for sub in self.session.subskills:
            sub.last_checked_at = "2026-01-01T12:00:00+00:00"
        reviews = due_reviews(self.session)
        self.assertEqual(reviews[0]["subskill_id"], "a")
        self.assertEqual(reviews[0]["knockout_targets"], ["b", "c", "d"])

    def test_strongest_path_wins_even_if_a_shorter_path_exists(self) -> None:
        a, b, c, _ = self.session.subskills
        a.prereqs = ["b", "c"]
        b.prereqs = ["c"]
        c.prereqs = ["d"]
        set_encompass(self.session, "a", "b", 0.9)
        set_encompass(self.session, "b", "c", 0.8)

        self.assertEqual(SkillGraph(self.session).ancestors("a"), {"b": 1, "c": 1, "d": 2})
        self.assertEqual(SkillGraph(self.session).descendants("d"), {"c": 1, "a": 2, "b": 2})
        self.assertEqual(SkillGraph(self.session).flows("a"), {"b": 0.9, "c": 0.72, "d": 0.36})
        self.assertEqual(SkillGraph(self.session).flows("d", reverse=True)["a"], 0.36)

    def test_reused_skill_id_does_not_inherit_review_links(self) -> None:
        a = self.session.get_subskill("a")
        a.prereqs = ["b", "b", "c"]
        set_encompass(self.session, "a", "b", 0.75)
        set_encompass(self.session, "c", "b", 0.0)
        remove_subskill(self.session, "b")
        add_subskill(self.session, "b", "Different skill")

        self.assertEqual(a.prereqs, ["c"])
        self.assertEqual(SkillGraph(self.session).flows("a"), {"c": 0.5})
        self.assertNotIn("b", self.session.get_subskill("c").encompasses)

    def test_prerequisites_are_unique_and_removal_clears_legacy_duplicates(self) -> None:
        sub = add_subskill(self.session, "e", "E", prereqs=["b", "a", "b"])
        self.assertEqual(sub.prereqs, ["b", "a"])
        sub.prereqs.append("b")
        remove_prereq(self.session, "e", "b")
        self.assertEqual(sub.prereqs, ["a"])

    def test_cross_branch_paths_inform_only_active_choices(self) -> None:
        a, b, c, d = self.session.subskills
        self.session.active_branch = "core"
        a.branch = c.branch = d.branch = "core"
        b.branch = "other"
        a.prereqs = ["b"]
        b.prereqs = ["c"]
        a.level, b.level, c.level, d.level = 0, 2, 4, 1
        self.assertEqual(select_default_focus(self.session), "d")
        d.level = 4
        self.assertEqual(select_default_focus(self.session), "a")

    def test_cli_full_weight_cycle_terminates_and_persists_each_effect_once(self) -> None:
        # The path into the cycle has weight 0.603729. Rounding it down while
        # searching used to make each trip around the cycle appear stronger.
        with tempfile.TemporaryDirectory() as state:
            tutor = Path(__file__).resolve().parents[1] / "tutor"

            def run(*args: str) -> None:
                result = subprocess.run(
                    [sys.executable, str(tutor), "--state-dir", state, *args],
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

            run(
                "init", "cycle", "--topic", "Cycle", "--mode", "exact",
                "--subskill", "a:A", "--subskill", "b:B", "--subskill", "c:C", "--subskill", "d:D",
                "--encompass", "a:b:0.777", "--encompass", "b:a:0.777",
                "--encompass", "b:c:0.777", "--encompass", "c:b:0.777",
                "--encompass", "c:d:1", "--encompass", "d:c:1",
            )
            run("place", "cycle", "a=3", "b=3", "c=3", "d=3", "--focus", "a")
            path = Path(state) / "cycle.json"
            run("check", "cycle", "a", "--outcome", "pass")
            skills = json.loads(path.read_text(encoding="utf-8"))["subskills"]
            self.assertEqual([s["implicit_review_credit"] for s in skills], [0, 0.1166, 0.0906, 0.0906])
            run("check", "cycle", "a", "--outcome", "fail")
            skills = json.loads(path.read_text(encoding="utf-8"))["subskills"]
            self.assertEqual([s["upward_penalty"] for s in skills], [0, 0.777, 0.6037, 0.6037])


class TestGraphWidget(unittest.TestCase):
    def test_output_path_rejects_a_symlinked_file_but_allows_a_symlinked_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real = root / "real"
            real.mkdir()
            page = real / "page.html"
            page.touch()
            for name, destination in (("live.html", page), ("dangling.html", real / "missing.html")):
                link = root / name
                link.symlink_to(destination)
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "symlink"):
                    graph_output_path(link)
            folder = root / "folder"
            folder.symlink_to(real, target_is_directory=True)
            self.assertEqual(graph_output_path(folder / "page.html"), page)
            self.assertEqual(graph_output_path(folder / "new.html"), real / "new.html")

    def test_card_lines_break_after_hyphens_without_changing_the_label(self) -> None:
        for label, lines in (
            ("-Superlongword", ["-Superlongword"]),
            ("High-Freq Oscillations", ["High-Freq", "Oscillations"]),
            ("Electromagnetism Basics", ["Electromagn…", "Basics"]),
        ):
            with self.subTest(label=label):
                self.assertEqual(_card_lines(label), lines)

    def test_state_leaves_out_defaults_and_keeps_review_fields(self) -> None:
        session = Session(
            slug="t", topic="T", created_at="", updated_at="", turn=1,
            subskills=[
                Subskill("constructor", "Constructor", level=2, implicit_review_credit=0.25, upward_penalty=0.5,
                         facets={"f1": "One", "f2": "Two"}, covered_facets=["f2"]),
                Subskill("open", "Open"),
                Subskill("locked", "Locked", prereqs=["open"]),
            ],
        )
        state = build_graph_state(session)["s"]
        speed = state["constructor"].pop("v", 1.0)
        self.assertGreater(speed, 0)
        self.assertEqual(state, {
            "constructor": {"l": 2, "s": "frontier", "c": 0.25, "p": 0.5, "f": ["f2"]},
            "open": {"s": "frontier"},
        })

    def test_every_host_embeds_the_same_state_and_loads_nothing_external(self) -> None:
        session = Session(
            slug="t", topic="T </script>", created_at="", updated_at="", turn=1,
            subskills=[Subskill("constructor", "Constructor", level=1), Subskill("toString", "To String")],
        )
        for host in (None, "codex", "claude"):
            with self.subTest(host=host):
                page = render_interactive_graph_html(session, host=host)
                self.assertEqual(embedded_json(page, "STATE"), build_graph_state(session))
                self.assertEqual([n["id"] for n in embedded_json(page, "GRAPH")["nodes"]], ["constructor", "toString"])
                for token in ("src=", "<link", "@import", "url(http", "https:", "graph_codex.css", "WIDGET -->", "innerHTML"):
                    self.assertNotIn(token, page)
                self.assertEqual("max-height: calc(100vh - 140px)" in page, host is None)

    def test_proto_skill_id_keeps_its_progress_and_fire_weight_in_js(self) -> None:
        session = Session(
            slug="js", topic="JS Prototypes", created_at="", updated_at="", turn=2,
            subskills=[
                Subskill("__proto__", "Dunder Proto", level=3),
                Subskill("lookup", "Prototype Lookup", level=1, prereqs=["__proto__"], encompasses={"__proto__": 0.9}),
            ],
        )
        page = render_interactive_graph_html(session, host="codex")
        state = embedded_json(page, "STATE")
        graph = embedded_json(page, "GRAPH")
        self.assertEqual(state["s"]["__proto__"]["l"], 3)
        self.assertEqual(graph["nodes"][1]["encompasses"]["__proto__"], 0.9)
        if shutil.which("node"):
            decls = "\n".join(line for line in page.splitlines() if line.startswith(("const GRAPH =", "const STATE =")))
            script = (
                f"{decls}\n"
                "const ownState = Object.hasOwn(STATE.s, '__proto__') ? STATE.s['__proto__'] : null;\n"
                "const enc = GRAPH.nodes[1].encompasses;\n"
                "const ownWeight = Object.hasOwn(enc, '__proto__') ? enc['__proto__'] : null;\n"
                "console.log(JSON.stringify({level: ownState && ownState.l, weight: ownWeight}));\n"
            )
            result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=5)
            self.assertEqual(json.loads(result.stdout), {"level": 3, "weight": 0.9})
