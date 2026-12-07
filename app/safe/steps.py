"""The steps of the ReadPolicy workflow (workflows.py), run by the worker."""
from __future__ import annotations

from temporalio import activity
from temporalio.exceptions import ApplicationError

from . import reading, service
from .workflows import TASK_QUEUE, WORKFLOWS


@activity.defn(name="safe.read_sections")
def read_sections(document_id: str) -> int:
    try:
        return service.read_sections(document_id)
    except reading.Unreadable as unreadable:
        raise ApplicationError(str(unreadable), type="unreadable", non_retryable=True) from None


@activity.defn(name="safe.find_rules")
def find_rules(document_id: str) -> int:
    return service.find_rules(document_id)


@activity.defn(name="safe.index_sections")
def index_sections(document_id: str) -> int:
    return service.index_sections(document_id)


@activity.defn(name="safe.check_conflicts")
def check_conflicts(document_id: str) -> int:
    return service.check_conflicts(document_id)


@activity.defn(name="safe.write_graph")
def write_graph(document_id: str) -> str:
    return service.write_graph(document_id)


@activity.defn(name="safe.finish")
def finish(document_id: str) -> dict:
    return service.finish(document_id)


ACTIVITIES = [read_sections, find_rules, index_sections, check_conflicts, write_graph, finish]
__all__ = ["TASK_QUEUE", "WORKFLOWS", "ACTIVITIES"]
