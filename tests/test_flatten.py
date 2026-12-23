"""Tests for merging a branched course into one flat course."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tutor_engine.cli import main
from tutor_engine.graph_widget import build_graph_structure
from tutor_engine.models import FinalAssessmentState
from tutor_engine.storage import SessionStore


class TestBranchFlatten(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name)

    def cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state-dir", str(self.state_dir), *argv])
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv: str) -> str:
        code, out, err = self.cli(*argv)
        self.assertEqual(code, 0, f"CLI failed ({argv}): {err}")
        return out

    def _init_branched_guitar(self, slug: str = "guitar") -> None:
        self.ok(
            "init", slug, "--topic", "Guitar", "--mode", "exact", "--embodied",
            "--branch", "hands:Fretting Hand|Hands",
            "--branch", "rhythm:Rhythm Patterns|Rhythm",
            "--branch", "songs:Playing Songs|Songs",
            "--subskill", "hands/open-chords:Open Chords|Chords",
            "--subskill", "hands/chord-changes:Chord Changes|Changes",
            "--subskill", "rhythm/strumming:Strumming|Strum",
            "--subskill", "rhythm/rhythm-patterns:Rhythm Patterns|Rhythm",
            "--subskill", "songs/full-songs:Full Songs|Songs",
            "--prereq", "chord-changes:open-chords",
            "--prereq", "rhythm-patterns:strumming",
            "--prereq", "full-songs:chord-changes,rhythm-patterns",
        )

    def test_flatten_merges_branches_preserves_state_and_renders_like_flat(self) -> None:
        self._init_branched_guitar("guitar")
        self.ok("place", "guitar", "open-chords=2", "chord-changes=1", "--focus", "open-chords")
        self.ok("misconception", "add", "guitar", "open-chords", "Presses too hard on barre chords")
        self.ok("check", "guitar", "open-chords", "--outcome", "pass", "--kind", "exercise", "--recall", "unprompted")

        out = self.ok("branch", "guitar", "--flatten")
        self.assertIn("Flattened", out)

        store = SessionStore(self.state_dir)
        flat = store.load("guitar")
        self.assertEqual(flat.phase, "teaching")
        self.assertEqual(flat.branches, {})
        self.assertEqual(flat.branch_short_names, {})
        self.assertIsNone(flat.active_branch)
        self.assertEqual(flat.completed_branches, [])
        self.assertEqual(flat.branch_assessments, {})
        self.assertEqual(flat.current_focus, "open-chords")
        self.assertEqual([s.id for s in flat.subskills], ["open-chords", "chord-changes", "strumming", "rhythm-patterns", "full-songs"])
        self.assertTrue(all(s.branch is None for s in flat.subskills))
        self.assertEqual({s.id: s.level for s in flat.subskills}, {
            "open-chords": 2, "chord-changes": 1, "strumming": 0, "rhythm-patterns": 0, "full-songs": 0,
        })
        # Nobody has tested these yet, so flattening must not say they were placed or checked
        for sid in ("strumming", "rhythm-patterns", "full-songs"):
            sub = flat.get_subskill(sid)
            self.assertEqual((sub.diagnostic_level, sub.last_checked_at, sub.last_reviewed_at, sub.last_checked_turn), (None,) * 4)
        self.assertEqual(flat.get_subskill("full-songs").prereqs, ["chord-changes", "rhythm-patterns"])
        self.assertEqual(len(flat.checks), 1)
        self.assertEqual(len(flat.misconceptions), 1)

        # Save + reload round-trip cleanly
        store.save(flat)
        reloaded = store.load("guitar")
        self.assertEqual(reloaded.to_dict(), flat.to_dict())

        # Compare map, next, and graph structure against a course created flat with identical nodes
        map_out = self.ok("map", "guitar")
        self.assertIn("Topic: Guitar  ", map_out)
        self.assertNotIn("Guitar (Fretting", map_out)
        self.assertIn("Strumming", map_out)
        self.assertIn("<- current focus", map_out)

        all_map = self.ok("map", "guitar", "--all-branches")
        self.assertNotIn("[Fretting Hand]", all_map)

        nxt = json.loads(self.ok("next", "guitar", "--json"))
        self.assertEqual(nxt["phase"], "teaching")
        self.assertEqual(nxt["subskill_id"], "open-chords")

        # Graph renders cleanly as a flat single-group graph
        struct = build_graph_structure(reloaded)
        self.assertFalse(struct["has_branches"])
        self.assertEqual([b["id"] for b in struct["branches"]], ["_all"])
        self.assertTrue(all(n["branch"] == "_all" for n in struct["nodes"]))
        for flag in ("--html", "--codex", "--claude"):
            html_out = self.ok("graph", "guitar", flag, "-")
            self.assertIn('"has_branches":false', html_out)

        # Strumming is now unlocked and focusable immediately
        self.ok("focus", "guitar", "strumming")
        self.assertEqual(store.load("guitar").current_focus, "strumming")

    def test_flatten_keeps_the_record_of_a_failed_final(self) -> None:
        self._init_branched_guitar("retry")
        self.ok("place", "retry", "open-chords=4", "chord-changes=4")
        store = SessionStore(self.state_dir)
        sess = store.load("retry")
        failed = FinalAssessmentState(attempt_number=2, passed_subskills=["open-chords"], failed_subskills=["chord-changes"])
        sess.final_assessment = failed
        store.save(sess)
        self.ok("branch", "retry", "rhythm")
        self.ok("place", "retry", "strumming=1", "rhythm-patterns=0")
        self.ok("branch", "retry", "--flatten")
        flat = store.load("retry")
        self.assertEqual(flat.branch_assessments, {"hands": failed})
        self.assertEqual(flat.final_assessment.attempt_number, 2)

    def test_flatten_refuses_flat_diagnostic_and_finished_or_active_assessments(self) -> None:
        # 1. Refuses already-flat course
        self.ok("init", "plain", "--topic", "Guitar", "--mode", "exact", "--subskill", "chords:Chords")
        self.ok("place", "plain", "chords=1")
        code, _, err = self.cli("branch", "plain", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("no branches", err.lower())

        # 2. Refuses mid-diagnostic branched course
        self._init_branched_guitar("diag")
        code, _, err = self.cli("branch", "diag", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("diagnostic", err.lower())

        # 3. Refuses when a branch already finished its final assessment (must not silently discard)
        self._init_branched_guitar("done-br")
        self.ok("place", "done-br", "open-chords=4", "chord-changes=4")
        self.ok("override", "pass-final", "done-br", "--approved-by-user", "--reason", "finished fretting branch")
        # Even after switching to another teaching branch, finished fretting assessment must not be discarded
        self.ok("branch", "done-br", "rhythm")
        self.ok("place", "done-br", "strumming=1", "rhythm-patterns=0")
        code, _, err = self.cli("branch", "done-br", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("assessment", err.lower())
        self.assertEqual(SessionStore(self.state_dir).load("done-br").completed_branches, ["hands"])

        # 4. Refuses during an active final assessment
        self._init_branched_guitar("in-fa")
        self.ok("place", "in-fa", "open-chords=4", "chord-changes=4")
        self.ok("final-start", "in-fa", "--force")
        code, _, err = self.cli("branch", "in-fa", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("final assessment", err.lower())

        # 5. Refuses ambiguous CLI usage (both branch and --flatten, or neither)
        code_both, _, _ = self.cli("branch", "done-br", "hands", "--flatten")
        code_none, _, _ = self.cli("branch", "done-br")
        self.assertEqual((code_both, code_none), (1, 1))


if __name__ == "__main__":
    unittest.main()
