"""Deploy state survives a restart; runtime faults do not (no database needed)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "shopkit"))
from shopkit.app import Service  # noqa: E402
from shopkit.chaos import ChaosState, DeployLog  # noqa: E402
from shopkit.config import Settings  # noqa: E402


def fresh(tmp_path) -> Service:
    """A Service as it looks right after process start, without opening a DB pool."""
    svc = object.__new__(Service)
    svc.settings = Settings(service="payments", state_dir=str(tmp_path))
    svc.chaos = ChaosState()
    svc.deploys = DeployLog(stable_version="v1.4.2")
    svc.versions = []
    svc.set_version = svc.versions.append
    svc.load_state()
    return svc


def test_bad_deploy_survives_restart_but_leaks_do_not(tmp_path):
    before = fresh(tmp_path)
    before.chaos.set("bad_deploy", {"error_rate": 0.45, "version": "v1.5.0"})
    before.deploys.deploy("v1.5.0", note="release 1.5.0")
    before.save_state()
    after = fresh(tmp_path)  # the container restarted
    assert after.deploys.current == "v1.5.0" and after.chaos.is_("bad_deploy")
    assert after.chaos.param("error_rate", 0) == 0.45 and after.versions == ["v1.5.0"]

    leaky = fresh(tmp_path)
    leaky.chaos.clear()
    leaky.deploys.rollback()
    leaky.save_state()
    leaky.chaos.set("memory_leak", {"chunk_mb": 2})  # runtime fault: never written to disk
    leaky.save_state()
    restarted = fresh(tmp_path)
    assert restarted.chaos.fault is None and restarted.deploys.current == "v1.4.2"


def test_no_state_dir_means_in_memory_only(tmp_path):
    svc = object.__new__(Service)
    svc.settings = Settings(service="users", state_dir=None)
    svc.chaos, svc.deploys = ChaosState(), DeployLog(stable_version="v1.4.2")
    svc.save_state()
    svc.load_state()
    assert list(tmp_path.iterdir()) == []
