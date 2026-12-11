"""The roster sync must not run against a Yahoo file the pull failed to refresh."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "data_pipeline"))

from smart_update_all import SmartDataPipeline  # noqa: E402


def _pipeline(monkeypatch, pull_succeeds):
    pipeline = SmartDataPipeline()
    ran = []

    def fake_run(name, reason=""):
        ran.append(name)
        return pull_succeeds if name == "update_yahoo_players.py" else True

    monkeypatch.setattr(pipeline, "run_script", fake_run)
    monkeypatch.setattr(pipeline.manager, "should_update_yahoo_rosters", lambda: True)
    pipeline.update_roster_data()
    pipeline.sync_rosters()
    return ran


def test_sync_is_skipped_when_the_yahoo_pull_fails(monkeypatch):
    assert "roster_sync.py" not in _pipeline(monkeypatch, pull_succeeds=False)


def test_sync_runs_after_a_good_pull(monkeypatch):
    assert "roster_sync.py" in _pipeline(monkeypatch, pull_succeeds=True)
