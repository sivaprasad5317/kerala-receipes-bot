"""Runs the fully mocked rehearsal (real clients, mocked HTTP) and checks the outcome."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from dry_run_mocked import simulate  # noqa: E402


def test_full_flow_with_mocked_apis():
    r = simulate(verbose=False)
    rows = {row[0]: row for row in r["rows"]}
    assert r["exit_codes"] == (0, 0)
    assert rows[1][2] == "posted" and rows[1][3] == "2026-12-07 10:20"
    assert rows[1][4] == "https://www.instagram.com/p/DEMO123/"
    assert rows[1][5] == "https://www.facebook.com/111/posts/9001"
    assert rows[2][1] == "Kappa and Meen Curry"  # queue was empty, Gemini suggested a dish
    assert rows[2][2] == "drafted"  # dry run did not publish it
    assert r["graph_posts_during_dry_run"] == 0
    assert "api.cloudflare.com" not in r["hosts"]  # no AI images any more
    out = r["telegram_out"]
    prompt = out[2]
    assert prompt.startswith("Create a realistic photo of Puttu and kadala") and "ChatGPT" not in prompt
    text = "\n".join(out)
    assert "Posts in the last 24h: 0" in text and "🎉 Posted #1 Puttu and kadala" in text
    assert "Spam" not in text  # stranger ignored
    assert "[DRY RUN] Would post #2 Kappa and Meen Curry" in text
    assert any(t.startswith("Create a realistic photo of Kappa") for t in out)  # prompt has no [DRY RUN]
