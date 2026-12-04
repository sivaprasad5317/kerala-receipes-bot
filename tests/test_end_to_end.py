"""Runs the fully mocked rehearsal (real clients, mocked HTTP) and checks the outcome."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from dry_run_mocked import simulate  # noqa: E402


def test_full_flow_with_mocked_apis():
    r = simulate(verbose=False)
    rows = {row[0]: row for row in r["rows"]}
    assert r["exit_codes"] == (0, 0)
    assert rows[1][2] == "posted" and rows[1][3] == "2026-12-07 13:00"
    assert rows[1][4] == "https://www.instagram.com/p/DEMO123/"
    assert rows[1][5] == "https://www.facebook.com/111/posts/9001"
    assert rows[2][1] == "Kappa and Meen Curry"  # queue ran dry, Gemini suggested a dish
    assert rows[2][2] == "approved"  # dry run did not publish it
    assert r["post_log"] == "2026-12-07 13:00"
    assert r["graph_posts_during_dry_run"] == 0
    # Gemini's counter resets at midnight Pacific (13:30 IST), so only the 21:05 calls show; images reset 05:30 IST
    assert r["gemini_calls"] == "2" and r["images"] == "4"  # one image per run
    assert rows[4][2] == "drafted"  # the dry run's draft was written to the Sheet
    assert rows[2][3] == "2026-12-07 21:00"
    out = "\n".join(r["telegram_out"])
    assert "Queued #1" in out and "Scheduled posts in last 24h: 0/4" in out
    assert "Approved #1" in out and "🎉 Posted" in out
    assert "/pause" not in out and "Paused ⏸" not in out  # stranger ignored
    assert "[DRY RUN] Would post #2 Kappa and Meen Curry" in out
