"""``build_graph`` method guard: only graph-owned methods wire, the rest fail loud.

P2-2: ``detector_only``/``forecaster_only`` are routed by the scheduler and the
backtest engine *before* the graph, so a programmatic caller that passes one
must get a clear error instead of silently running the LLM trader → risk path.
``multi_agent``/``fixed_fusion`` stay accepted (their behaviour is pinned in
``test_agents_graph.py``). Fixtures are reused from that module — no Mongo, no
network, no LLM calls.
"""

from __future__ import annotations

import pytest
from test_agents_graph import make_deps

from app.agents.graph import build_graph
from app.llm.fake import FakeLLM


@pytest.mark.parametrize("method", ["detector_only", "forecaster_only", "bogus"])
def test_build_graph_rejects_methods_it_does_not_own(method: str) -> None:
    deps = make_deps(FakeLLM(), method=method)
    with pytest.raises(ValueError, match=method):
        build_graph(deps)


@pytest.mark.parametrize("method", ["multi_agent", "fixed_fusion"])
def test_build_graph_accepts_graph_owned_methods(method: str) -> None:
    graph = build_graph(make_deps(FakeLLM(), method=method))
    assert graph is not None
