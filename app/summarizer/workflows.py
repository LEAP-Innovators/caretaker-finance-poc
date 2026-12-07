"""The Summarizer on Temporal (the pattern is in app/temporal.py).

    AnswerQuestion(chat_id, question, person_id, caller_id, today, conversation_id?)
      1. summarizer.answer    the question loop (turn.py) over the look-ups (lookups.py); the model call goes through
                              LiteLLM and shows in Langfuse as summarizer.answer, grouped by conversation id. The
                              answer is saved under the chat id (one turn), so a retried step returns the same answer.
                              conversation_id ties turns together for follow-ups.

Further steps (the policies come from SAFE, app/safe) are added here as their own steps, called by name.
This file holds only the workflow: it imports nothing from the app, so Temporal can replay it safely.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

TASK_QUEUE = "summarizer"


@dataclass
class ChatRequest:
    chat_id: str
    question: str
    person_id: str | None
    caller_id: str
    today: str | None = None
    conversation_id: str | None = None
    month: str | None = None  # the month on the person's screen


@workflow.defn(name="AnswerQuestion")
class AnswerQuestion:
    @workflow.run
    async def run(self, request: ChatRequest) -> dict:
        return await workflow.execute_activity(
            "summarizer.answer", request, result_type=dict,
            summary="Look up the receipts, ask the model, check every figure against the receipts",
            start_to_close_timeout=timedelta(seconds=150),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=2))


WORKFLOWS = [AnswerQuestion]
