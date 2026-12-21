from workflow_hub.engine import dry_run, execute


def make_flow(ids):
    return {
        "name": "trace-order", "version": 1,
        "nodes": [{"id": "start", "type": "start"}, {"id": "end", "type": "end"}] + [
            {"id": i, "type": "trace", "config": {"message": i}} for i in reversed(ids)
        ],
        "edges": [{"from": "start", "to": i} for i in ids] + [{"from": i, "to": "end"} for i in ids],
    }


def test_sibling_trace_order_matches_declared_edges_and_preview():
    names = [f"job_{n}" for n in [4, 1, 9, 3, 5, 2, 6, 8]]
    flow = make_flow(names)
    result = execute(flow)
    assert result["status"] == "succeeded"
    assert result["trace"] == names
    assert [row["node"] for row in result["logs"]] == dry_run(flow)["order"]


def test_resuming_after_start_reuses_the_same_activation_order():
    names = ["osx", "win", "linux", "bsd"]
    result = execute(make_flow(names), prior={"start": {"started": True}})
    assert result["trace"] == names
    assert all(count == 1 for job, count in result["attempts"].items() if job != "start")
