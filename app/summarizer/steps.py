"""The step of the AnswerQuestion workflow (workflows.py), run by the worker."""
from __future__ import annotations

from temporalio import activity

from ..temporal import refuse
from . import service
from .workflows import TASK_QUEUE, WORKFLOWS, ChatRequest


def answer_request(request: ChatRequest) -> dict:
    return service.ask(request.chat_id, request.question, request.person_id, request.caller_id, request.today,
                       conversation_id=request.conversation_id, screen_month=request.month)


@activity.defn(name="summarizer.answer")
def answer(request: ChatRequest) -> dict:
    try:
        return answer_request(request)
    except service.Refused as error:
        raise refuse(error.reason, error.status) from None


ACTIVITIES = [answer]
__all__ = ["TASK_QUEUE", "WORKFLOWS", "ACTIVITIES"]
