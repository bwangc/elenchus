"""Public facade for the Socratic Tutor evaluation, scheduling, curriculum, and advisor rules."""

from __future__ import annotations

from .advisor import (
    calibration_stats,
    discipline_pulse,
    next_action,
    skepticism_tier,
    weakest_areas,
)
from .assessment import (
    CheckResult,
    apply_diagnostic_placement,
    apply_user_requested_override,
    missing_promotion_requirements,
    promote_subskill,
    record_check,
    record_diagnostic_question,
    record_explanation,
    start_final_assessment,
)
from .curriculum import (
    add_facet,
    add_misconception,
    add_prereq,
    add_subskill,
    add_thesis,
    facet_coverage_summary,
    flatten_branches,
    remove_encompass,
    remove_prereq,
    remove_subskill,
    resolve_misconception,
    select_default_focus,
    set_encompass,
    set_focus,
    switch_branch,
    update_thesis,
)
from .spaced_review import (
    due_reviews,
    topic_learning_speed as _topic_learning_speed,
)

__all__ = [
    "CheckResult",
    "_topic_learning_speed",
    "add_facet",
    "add_misconception",
    "add_prereq",
    "add_subskill",
    "add_thesis",
    "apply_diagnostic_placement",
    "apply_user_requested_override",
    "calibration_stats",
    "discipline_pulse",
    "due_reviews",
    "facet_coverage_summary",
    "flatten_branches",
    "missing_promotion_requirements",
    "next_action",
    "promote_subskill",
    "record_check",
    "record_diagnostic_question",
    "record_explanation",
    "remove_encompass",
    "remove_prereq",
    "remove_subskill",
    "resolve_misconception",
    "select_default_focus",
    "set_encompass",
    "set_focus",
    "skepticism_tier",
    "start_final_assessment",
    "switch_branch",
    "update_thesis",
    "weakest_areas",
]
