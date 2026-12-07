"""MJ-REQ-227: deterministic ceilings keep test resources bounded."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict

from services.agents.registry import AgentTool, ToolClass, ToolRegistry
from services.agents.runtime import (
    AgentRuntime,
    MAX_RUN_DURATION_MS,
    MAX_RUN_PAGES,
)
from services.ai.cost_controls import AICostPolicy, CandidateScore
from services.ai.consumer import AIJobEvaluation, AIJobInput, consume_ai_candidates
from workers.operations import CATEGORY_LIMITS, category_limit, limit


class _ProfileStore:
    def profile(self, profile_id):
        if profile_id != "fixture":
            raise ValueError("PROFILE_NOT_FOUND")
        return {"id": profile_id}


class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    value: str


class _Output(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    value: str


class _CountingRouter:
    def __init__(self):
        self.calls = []

    def generate_structured(self, **kwargs):
        self.calls.append(kwargs)
        return AIJobEvaluation(category="REVIEW", rationale="Synthetic bounded result.")


class TestResourceLimitsTests(unittest.TestCase):
    def runtime(self, registry=None):
        return AgentRuntime(
            _ProfileStore(), registry or ToolRegistry(),
            profile_id="fixture", task="job_match",
        )

    def test_agent_runtime_rejects_invalid_duration_and_page_limits_before_a_run(self):
        runtime = self.runtime()
        invalid_duration = (
            -1, 0, MAX_RUN_DURATION_MS + 1, 1.0, "120000", None, True, float("inf"),
        )
        invalid_pages = (
            -1, 0, MAX_RUN_PAGES + 1, 1.0, "100", True, float("inf"),
        )

        with patch("services.agents.runtime.append_agent_event") as append:
            for value in invalid_duration:
                with self.subTest(kind="duration", value=value), self.assertRaises(ValueError):
                    runtime.run([], max_duration_ms=value)
            for value in invalid_pages:
                with self.subTest(kind="pages", value=value), self.assertRaises(ValueError):
                    runtime.run([], max_pages=value)
            append.assert_not_called()

        with patch("services.agents.runtime.append_agent_event") as append:
            result = runtime.run(
                [], max_duration_ms=MAX_RUN_DURATION_MS, max_pages=MAX_RUN_PAGES,
            )
        self.assertEqual(result["state"], "COMPLETED")
        self.assertEqual(result["max_pages"], MAX_RUN_PAGES)
        self.assertEqual(result["pages_consumed"], 0)
        self.assertEqual(append.call_count, 2)
        started = append.call_args_list[0].args[3]
        self.assertEqual(started["max_duration_ms"], MAX_RUN_DURATION_MS)
        self.assertEqual(started["max_pages"], MAX_RUN_PAGES)

    def test_page_consuming_runtime_without_a_budget_fails_before_external_work(self):
        external_work = []

        def fetch_page(value, context):
            context.consume_page()
            external_work.append(value.value)
            return {"value": value.value}

        registry = ToolRegistry()
        registry.register(AgentTool(
            "fetch_page", "Reserve a page before a synthetic fetch", ToolClass.READ,
            _Input, _Output, fetch_page,
        ))
        runtime = self.runtime(registry)

        with patch("services.agents.runtime.append_agent_event"):
            result = runtime.run([
                {"name": "fetch_page", "arguments": {"value": "must-not-start"}},
            ])

        self.assertEqual(result["state"], "LIMIT_REACHED")
        self.assertEqual(result["stop_reason"], "PAGE_BUDGET_REQUIRED")
        self.assertEqual(result["pages_consumed"], 0)
        self.assertEqual(external_work, [])

    def test_every_operation_category_accepts_its_maximum_and_rejects_more(self):
        for category, (default, maximum) in CATEGORY_LIMITS.items():
            variable = "MJOBS_" + category.upper() + "_CONCURRENCY"
            with self.subTest(category=category, boundary="missing-default"), \
                    patch.dict(os.environ, {}, clear=True):
                self.assertEqual(category_limit(category), default)
            with self.subTest(category=category, boundary="maximum"), \
                    patch.dict(os.environ, {variable: str(maximum)}, clear=True):
                self.assertEqual(category_limit(category), maximum)
            with self.subTest(category=category, boundary="above-maximum"), \
                    patch.dict(os.environ, {variable: str(maximum + 1)}, clear=True), \
                    self.assertRaises(ValueError):
                category_limit(category)
            for invalid in ("", "0", "-1", "1.5", "many", "inf"):
                with self.subTest(category=category, value=invalid), \
                        patch.dict(os.environ, {variable: invalid}, clear=True), \
                        self.assertRaises(ValueError):
                    category_limit(category)

        maximum = CATEGORY_LIMITS["application_automation"][1]
        with patch.dict(os.environ, {
            "MJOBS_APPLICATION_AUTOMATION_CONCURRENCY": str(maximum),
        }, clear=True):
            for kind in (
                "APPLY_MOCK", "APPLICATION_FORM_REVIEW",
                "APPLICATION_DRY_RUN", "MANUAL_AUTH",
            ):
                with self.subTest(browser_application_kind=kind):
                    self.assertEqual(limit(kind), maximum)

        for missing in (None, "", "browser", "unknown"):
            with self.subTest(missing_category=missing), self.assertRaises(ValueError):
                category_limit(missing)

    def test_ai_policy_caps_plan_and_provider_calls_at_admitted_candidates(self):
        public_maximum = AICostPolicy(
            minimum_score=0,
            max_input_candidates=100,
            max_ai_candidates=75,
            max_document_candidates=20,
        )
        maximum_plan = public_maximum.plan([
            CandidateScore(f"job-{index:03}", 100, document_reviewed=True)
            for index in range(100)
        ])
        self.assertEqual(len(maximum_plan.ai_candidate_ids), 75)
        self.assertEqual(len(maximum_plan.document_candidate_ids), 20)
        self.assertTrue(
            set(maximum_plan.document_candidate_ids).issubset(maximum_plan.ai_candidate_ids)
        )

        router = _CountingRouter()
        jobs = [
            AIJobInput(
                f"candidate-{index}", 100 - index,
                "Synthetic role", "Fixture employer", "Fixture-only description.",
                reviewed=True,
            )
            for index in range(6)
        ]
        result = consume_ai_candidates(
            jobs,
            AICostPolicy(
                minimum_score=0, max_input_candidates=6,
                max_ai_candidates=2, max_document_candidates=1,
            ),
            router,
        )
        self.assertEqual(len(router.calls), 2)
        self.assertEqual(
            tuple(job_id for job_id, _evaluation in result.evaluations),
            ("candidate-0", "candidate-1"),
        )
        self.assertEqual(result.document_candidate_ids, ("candidate-0",))

        disabled_router = _CountingRouter()
        disabled = consume_ai_candidates(
            jobs,
            AICostPolicy(
                minimum_score=0, max_input_candidates=6,
                max_ai_candidates=0, max_document_candidates=0,
            ),
            disabled_router,
        )
        self.assertEqual(disabled.evaluations, ())
        self.assertEqual(disabled.document_candidate_ids, ())
        self.assertEqual(disabled_router.calls, [])

    def test_ai_policy_and_inputs_fail_closed_when_invalid_or_unbounded(self):
        invalid_policies = (
            {"max_input_candidates": -1},
            {"max_input_candidates": 100_001},
            {"max_ai_candidates": -1},
            {"max_ai_candidates": 100_001},
            {"max_ai_candidates": 1, "max_document_candidates": 2},
            {"max_ai_candidates": None},
            {"max_ai_candidates": 1.0},
            {"max_ai_candidates": True},
            {"max_ai_candidates": float("inf")},
        )
        for values in invalid_policies:
            with self.subTest(policy=values), self.assertRaises(ValueError):
                AICostPolicy(**values)

        for missing_or_invalid in (None, "", b"", {}, [None]):
            with self.subTest(candidates=missing_or_invalid), self.assertRaises(ValueError):
                AICostPolicy().plan(missing_or_invalid)

        router = _CountingRouter()

        def unbounded_candidates():
            index = 0
            while True:
                yield AIJobInput(
                    f"unbounded-{index}", 100,
                    "Synthetic role", "Fixture employer", "Fixture-only description.",
                )
                index += 1

        with self.assertRaisesRegex(ValueError, "AI_FUNNEL_INPUT_LIMIT"):
            consume_ai_candidates(
                unbounded_candidates(),
                AICostPolicy(max_input_candidates=2),
                router,
            )
        self.assertEqual(router.calls, [])


if __name__ == "__main__":
    unittest.main()
