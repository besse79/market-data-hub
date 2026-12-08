from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXPECTED = "OnCalendar=Tue..Sat *-*-* 13:00:00 UTC"


def test_installed_timer_templates_use_the_same_delayed_utc_schedule():
    timers = (
        ROOT / "scripts/systemd/mkd-daily-eod.timer",
        ROOT / "deploy/systemd/mkd-daily-eod.timer",
    )
    for timer in timers:
        content = timer.read_text(encoding="utf-8")
        assert [line for line in content.splitlines() if line.startswith("OnCalendar=")] == [EXPECTED]
        assert "Persistent=true" in content.splitlines()
        assert "Unit=mkd-daily-eod.service" in content.splitlines()
