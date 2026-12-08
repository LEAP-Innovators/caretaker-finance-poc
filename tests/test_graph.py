"""The graph (app/graph.py): what is logged when the database refuses it."""
def test_a_graph_failure_logs_the_databases_error_code_and_first_line(with_graph, client, monkeypatch, caplog):
    """Live, 8 Dec: on a new database server the graph was "unavailable" and nothing said what the server refused."""
    import logging

    import psycopg

    from app import graph

    def refused(conn, graph_name=None):
        raise psycopg.errors.InsufficientPrivilege("permission denied to create extension")

    monkeypatch.setattr(graph, "_ensure", refused)
    with caplog.at_level(logging.WARNING, logger="caretaker.graph"):
        try:
            graph.sync()
        except graph.GraphOff as off:
            assert off.reason == "graph_unavailable"
        else:
            raise AssertionError("the sync should have failed")
    assert "Graph not written (42501" in caplog.text
