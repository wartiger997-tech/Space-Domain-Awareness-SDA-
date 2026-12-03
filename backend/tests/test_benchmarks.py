"""Performance smoke benchmarks.

These are deselected from the default test run.  Run them explicitly with::

    PYTHONPATH=. pytest -m benchmark -s
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

from app.models.schemas import ConjunctionRequest
from app.services.conjunction import ConjunctionScreener
from app.services.propagator import propagate_entries
from app.services.reports import render_pdf


@pytest.mark.benchmark
def test_benchmark_propagate_10_objects(catalog):
    entries = catalog.get_many([25544, 20580, 43013, 40697, 44714])
    started = time.perf_counter()
    result = propagate_entries(entries, datetime.now(timezone.utc), 2.0, 60.0, "ECI")
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert result.positions.shape[1] == len(entries)
    print(f"\npropagate_10_objects_2h: {elapsed_ms:.2f} ms")


@pytest.mark.benchmark
def test_benchmark_conjunction_screen(catalog):
    screener = ConjunctionScreener(catalog)
    request = ConjunctionRequest(
        primary_ids=[25544],
        secondary_ids=catalog.default_secondaries(30),
        duration_hours=1,
        coarse_step_seconds=60,
        fine_step_seconds=1,
        max_results=5,
    )
    started = time.perf_counter()
    conjunctions = screener.screen(request)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert isinstance(conjunctions, list)
    print(f"\nscreen_1x30_1h: {elapsed_ms:.2f} ms")


@pytest.mark.benchmark
def test_benchmark_render_pdf(catalog):
    screener = ConjunctionScreener(catalog)
    request = ConjunctionRequest(
        primary_ids=[25544],
        secondary_ids=catalog.default_secondaries(30),
        duration_hours=1,
        coarse_step_seconds=60,
        fine_step_seconds=1,
        max_results=5,
    )
    conjunctions = screener.screen(request)
    if not conjunctions:
        pytest.skip("no conjunction available for PDF benchmark")
    started = time.perf_counter()
    content = render_pdf(conjunctions[0])
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert content.startswith(b"%PDF")
    print(f"\nrender_cdm_pdf: {elapsed_ms:.2f} ms")
