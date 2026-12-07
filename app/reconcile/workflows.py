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
        for activity, summary in (("reconcile.read_lines", "Read the transactions"),
                                  ("reconcile.match", "Reconcile each transaction with a receipt"),
                                  ("reconcile.check_unusual", "Raise exceptions: missing receipts, amount mismatches, unusual amounts")):
            await workflow.execute_activity(activity, request, summary=summary, start_to_close_timeout=TIMEOUT,
                                            retry_policy=RETRY)
        return await workflow.execute_activity("reconcile.finish", request, result_type=dict,
                                               summary="Count what is reconciled and the exceptions",
                                               start_to_close_timeout=TIMEOUT, retry_policy=RETRY)


WORKFLOWS = [ReconcileStatement]
