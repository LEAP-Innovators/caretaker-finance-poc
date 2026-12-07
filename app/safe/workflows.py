"""Reading a policy document into SAFE, on Temporal (the pattern is in app/temporal.py).

    ReadPolicy(document_id)
      1. safe.read_sections    the file into titled sections. A file SAFE cannot read fails the run (not retried)
      2. safe.find_rules       the rules each section states and the things it names (the model, checked word for
                               word against the section, or the words alone)
      3. safe.index_sections   each section as a vector, when a model for meaning is set
      4. safe.check_conflicts  every user policy against company policy again
      5. safe.write_graph      the document in SAFE's graph (a graph that is off or down never fails the run)
      6. safe.finish           the document is ready

Every step reads and writes by document id only, and is safe to run again. This file holds only the workflow: it
imports nothing from the app, so Temporal can replay it safely.
"""
from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

TASK_QUEUE = "safe"
STEPS = [
    ("safe.read_sections", "Read the document into sections", 60),
    ("safe.find_rules", "Find the rules each section states", 600),
    ("safe.index_sections", "Index the sections by meaning", 120),
    ("safe.check_conflicts", "Check own policies against company policy", 60),
    ("safe.write_graph", "Write the document into the SAFE graph", 60),
    ("safe.finish", "Mark the document ready", 30),
]


@workflow.defn(name="ReadPolicy")
class ReadPolicy:
    @workflow.run
    async def run(self, document_id: str) -> dict:
        result: dict = {}
        for name, summary, seconds in STEPS:
            done = await workflow.execute_activity(
                name, document_id, summary=summary,
                start_to_close_timeout=timedelta(seconds=seconds),
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=3,
                                         non_retryable_error_types=["unreadable"]))
            result[name.removeprefix("safe.")] = done
        return result["finish"] | {"graph": result["write_graph"]}


WORKFLOWS = [ReadPolicy]
