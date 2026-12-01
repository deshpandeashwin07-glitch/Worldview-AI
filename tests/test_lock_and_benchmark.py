import json

import pytest

from worldview.benchmark import hardware_report, save_report
from worldview.utils.lock import HeavyJobLock, JobLocked


def test_only_one_heavy_job_at_a_time(tmp_path):
    with HeavyJobLock(tmp_path, "collect"):
        with pytest.raises(JobLocked, match="collect"):
            HeavyJobLock(tmp_path, "ai-batch").acquire()
    with HeavyJobLock(tmp_path, "ai-batch"):   # free again after release
        pass


def test_stale_lock_is_cleared(tmp_path):
    (tmp_path / "heavy_job.lock").write_text(json.dumps({"pid": 999_999_999, "job": "crashed"}))
    with HeavyJobLock(tmp_path, "collect") as lock:
        assert json.loads(lock.path.read_text())["job"] == "collect"


def test_hardware_report_and_save(tmp_path):
    rep = hardware_report(tmp_path)
    assert rep.ram_total_gb > 0 and rep.recommendation
    assert set(rep.model_fit) == {"1-1.5B", "3-4B", "7-8B"}
    path = save_report(rep, tmp_path)
    assert json.loads(path.read_text())["cpu"]
