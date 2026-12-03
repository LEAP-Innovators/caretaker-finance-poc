from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

TASK_QUEUE = "reconcile"
RETRY = RetryPolicy(maximum_attempts=3)
TIMEOUT = timedelta(seconds=30)


@dataclass
class StatementRequest:
    statement_id: str
    person_id: str
    month: str
    file_name: str
    rows: list[dict]


@workflow.defn
class ReconcileStatement:
    @workflow.run
    async def run(self, request: StatementRequest) -> dict:
        for activity, summary in (("reconcile.read_lines", "Read the card statement lines"),
                                  ("reconcile.match", "Match each card payment to a saved bill"),
                                  ("reconcile.check_unusual", "Flag missing bills, differing and unusual amounts")):
            await workflow.execute_activity(activity, request, summary=summary, start_to_close_timeout=TIMEOUT,
                                            retry_policy=RETRY)
        return await workflow.execute_activity("reconcile.finish", request, result_type=dict,
                                               summary="Count what matched and what needs a look",
                                               start_to_close_timeout=TIMEOUT, retry_policy=RETRY)


WORKFLOWS = [ReconcileStatement]
