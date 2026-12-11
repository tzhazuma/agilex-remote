"""Exercise the walkup's terminal decision with inert hardware boundaries."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "s3_ar" / "tpose_walkup.py"


def view(height):
    return {"cx": 640.0, "h": height + 70.0, "h_kp": height,
            "quality": 0.5, "score": 0.9}


def replay(views, *options):
    spec = importlib.util.spec_from_file_location("walkup_under_test", SCRIPT)
    walkup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(walkup)
    fake_time = SimpleNamespace(time=lambda: 0.0, strftime=lambda _: "00:00:00",
                                sleep=lambda _: None)
    with (
        patch.object(sys, "argv", [str(SCRIPT), "--execute", "--no-kws-stop", *options]),
        patch.object(walkup, "time", fake_time),
        patch.object(walkup.threading, "Thread"),
        patch.object(walkup, "safety_gates", return_value=(True, {})),
        patch.object(walkup, "person_view", side_effect=views),
        patch.object(walkup, "post", return_value={"lease": "test-only"}),
        patch.object(walkup, "drive") as drive,
        patch.object(walkup, "write_state") as state,
        patch.object(walkup, "say", return_value={"ok": True}) as say,
    ):
        rc = walkup.main()
    assert all(call.args == (0.0, 0.0) for call in drive.call_args_list)
    return rc, state, say


def test_target_shrinking_before_first_step_does_not_announce_arrival():
    rc, state, say = replay([view(180), view(180), view(132), view(135)])
    say.assert_not_called()
    assert rc != 0
    assert state.call_args.kwargs["result"] == "camera faces rear"


def test_visible_target_at_accepted_framing_can_trigger_announcement():
    rc, _, say = replay([view(350), view(350)])
    assert rc == 0
    say.assert_called_once()


def test_target_lost_before_announcement_does_not_announce_arrival():
    rc, _, say = replay([view(350), None])
    say.assert_not_called()
    assert rc != 0
