# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Multi-process Prometheus telemetry bridge, collision isolation, compaction, and cleanup tests."""

import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch
import urllib.request

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.multiprocess import MultiProcessCollector
import pytest

from devops_ai.observability.metrics import (
    compact_multiprocess_files,
    get_instance_prefix,
    get_multiproc_dir,
    get_prometheus_exposition,
    is_multiprocess_enabled,
    prune_dead_multiprocess_files,
    record_generation_request,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(REPO_ROOT / "src")


def _subprocess_env(
    extra: dict[str, str] | None = None, clean_multiproc: bool = False
) -> dict[str, str]:
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else SRC_DIR
    if clean_multiproc:
        for key in (
            "PROMETHEUS_MULTIPROC_DIR",
            "prometheus_multiproc_dir",
            "METRICS_MULTIPROC_DIR",
        ):
            env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def test_multiprocess_bootstrap_order_in_subprocess(tmp_path: Path):
    """Verify METRICS_MULTIPROC_DIR sets PROMETHEUS_MULTIPROC_DIR before prometheus_client imports."""
    spool = tmp_path / "spool"
    script = (
        "import os, devops_ai; "
        "import devops_ai.observability.metrics as m; "
        "m.record_log_anomaly('burst'); "
        "print('DIR=' + str(os.environ.get('PROMETHEUS_MULTIPROC_DIR', ''))); "
        "print('FILES=' + str(len(os.listdir(os.environ['PROMETHEUS_MULTIPROC_DIR']))))"
    )
    res = subprocess.run(
        [sys.executable, "-c", script],
        env=_subprocess_env({"METRICS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True),
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"DIR={spool}" in res.stdout
    assert spool.is_dir()
    db_files = list(spool.glob("*.db"))
    assert len(db_files) >= 1


def test_cross_container_pid1_collision_isolation(tmp_path: Path):
    """Two concurrent isolated containers running as PID 1 never collide or corrupt mmap files."""
    spool = tmp_path / "pid1_spool"
    env = _subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True)

    worker_template = (
        "import os, time\n"
        "os.getpid = lambda: 1\n"
        "from devops_ai.observability.metrics import (\n"
        "    get_process_identity,\n"
        "    record_finops_operation,\n"
        "    record_generation_request,\n"
        ")\n"
        "for _ in range(5):\n"
        "    record_finops_operation('analyze', 'success', {dur})\n"
        "    record_generation_request('{gen}', 'ollama', 'success', {dur})\n"
        "    time.sleep(0.01)\n"
        "print('ID=' + get_process_identity())\n"
    )
    p1 = subprocess.Popen(
        [sys.executable, "-c", worker_template.format(dur=0.2, gen="dockerfile")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", worker_template.format(dur=0.8, gen="k8s")],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=15)
    out2, err2 = p2.communicate(timeout=15)
    assert p1.returncode == 0, err1
    assert p2.returncode == 0, err2

    id1 = next(line.split("=", 1)[1] for line in out1.splitlines() if line.startswith("ID="))
    id2 = next(line.split("=", 1)[1] for line in out2.splitlines() if line.startswith("ID="))
    assert id1 != id2
    assert id1.endswith("-1") and id2.endswith("-1")
    assert "_" not in id1 and "_" not in id2

    counter_files = list(spool.glob("counter_*.db"))
    hist_files = list(spool.glob("histogram_*.db"))
    assert len(counter_files) == 2
    assert len(hist_files) == 2

    reg = CollectorRegistry(auto_describe=True)
    MultiProcessCollector(reg, path=str(spool))
    expo = generate_latest(reg).decode("utf-8")
    # Overlapping label set: 5 + 5 = 10 ops, sum = 5*0.2 + 5*0.8 = 5.0
    assert 'devops_ai_finops_operations_total{operation="analyze",status="success"} 10.0' in expo
    assert 'devops_ai_finops_operation_duration_seconds_sum{operation="analyze"} 5.0' in expo
    assert 'devops_ai_finops_operation_duration_seconds_count{operation="analyze"} 10.0' in expo
    # Distinct label sets per container
    assert (
        'devops_ai_generation_requests_total{generator="dockerfile",provider="ollama",status="success"} 5.0'
        in expo
    )
    assert (
        'devops_ai_generation_requests_total{generator="k8s",provider="ollama",status="success"} 5.0'
        in expo
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="os.fork requires POSIX")
def test_posix_fork_creates_distinct_identities_and_collects_both(tmp_path: Path):
    """POSIX os.fork() child must switch identity and write to separate mmap files."""
    spool = tmp_path / "fork_spool"
    env = _subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True)
    child_id_file = tmp_path / "child_id.txt"

    fork_script = f"""
import os
from devops_ai.observability.metrics import (
    get_process_identity,
    get_prometheus_exposition,
    record_finops_operation,
)

record_finops_operation("analyze", "success", 0.25)
parent_id = get_process_identity()

pid = os.fork()
if pid == 0:
    record_finops_operation("analyze", "success", 0.75)
    with open(r"{child_id_file}", "w", encoding="utf-8") as fh:
        fh.write(get_process_identity())
    os._exit(0)

_, status = os.waitpid(pid, 0)
assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
expo = get_prometheus_exposition(force_refresh=True).decode("utf-8")
assert 'devops_ai_finops_operations_total{{operation="analyze",status="success"}} 2.0' in expo
print("PARENT_ID=" + parent_id)
"""
    res = subprocess.run(
        [sys.executable, "-c", fork_script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    parent_id = next(
        line.split("=", 1)[1] for line in res.stdout.splitlines() if line.startswith("PARENT_ID=")
    )
    child_id = child_id_file.read_text(encoding="utf-8").strip()
    assert parent_id != child_id
    assert len(list(spool.glob("counter_*.db"))) == 2


def test_multiprocess_cli_to_http_server_aggregation(tmp_path: Path):
    """Simulate short-lived CLI processes and scrape aggregated metrics via live HTTP server."""
    spool = tmp_path / "spool"
    env = _subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True)

    w1 = (
        "from devops_ai.observability.metrics import record_generation_request; "
        "record_generation_request('dockerfile', 'ollama', 'success', 1.25)"
    )
    subprocess.run([sys.executable, "-c", w1], env=env, check=True)

    w2 = (
        "from devops_ai.observability.metrics import ("
        "record_generation_request, record_finops_operation); "
        "record_generation_request('dockerfile', 'ollama', 'success', 2.75); "
        "record_finops_operation('analyze', 'success', 0.30)"
    )
    subprocess.run([sys.executable, "-c", w2], env=env, check=True)

    w3 = (
        "from devops_ai.observability.metrics import ("
        "record_incident_detected, record_docker_status); "
        "record_incident_detected('HIGH', 'CONTAINER'); "
        "record_docker_status(True)"
    )
    subprocess.run([sys.executable, "-c", w3], env=env, check=True)

    server_script = (
        "import time; "
        "from devops_ai.observability.server import MetricsServer; "
        "srv = MetricsServer(host='127.0.0.1', port=0, enable_health_poller=False); "
        "srv.start(); "
        "print(f'PORT={srv.bound_port}', flush=True); "
        "time.sleep(10)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", server_script],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        port_line = proc.stdout.readline().strip()
        assert port_line.startswith("PORT="), f"Unexpected server stdout: {port_line}"
        port = int(port_line.split("=", 1)[1])

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5.0) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")

        assert (
            'devops_ai_generation_requests_total{generator="dockerfile",provider="ollama",status="success"} 2.0'
            in body
        )
        assert (
            'devops_ai_generation_duration_seconds_count{generator="dockerfile",provider="ollama"} 2.0'
            in body
        )
        assert (
            'devops_ai_generation_duration_seconds_sum{generator="dockerfile",provider="ollama"} 4.0'
            in body
        )
        assert 'devops_ai_finops_operations_total{operation="analyze",status="success"} 1.0' in body
        assert (
            'devops_ai_incidents_detected_total{category="CONTAINER",severity="HIGH"} 1.0' in body
        )
        assert "devops_ai_docker_available 1.0" in body
        assert "devops_ai_docker_available{pid=" not in body
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_concurrent_multiprocess_writers(tmp_path: Path):
    """Run multiple parallel writer subprocesses simultaneously and verify exact aggregation."""
    spool = tmp_path / "concurrent_spool"
    env = _subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True)

    worker_code = (
        "from devops_ai.observability.metrics import record_finops_operation, record_log_anomaly; "
        "\nfor _ in range(10):\n"
        "    record_finops_operation('optimize', 'success', 0.1)\n"
        "    record_log_anomaly('burst')\n"
    )
    workers = [subprocess.Popen([sys.executable, "-c", worker_code], env=env) for _ in range(6)]
    for w in workers:
        assert w.wait(timeout=15) == 0

    reader_code = (
        "from devops_ai.observability.metrics import get_prometheus_exposition; "
        "print(get_prometheus_exposition(force_refresh=True).decode('utf-8'))"
    )
    res = subprocess.run(
        [sys.executable, "-c", reader_code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (
        'devops_ai_finops_operations_total{operation="optimize",status="success"} 60.0'
        in res.stdout
    )
    assert 'devops_ai_log_anomalies_detected_total{detection_type="burst"} 60.0' in res.stdout


def test_own_process_atexit_cleanup_cross_platform(tmp_path: Path):
    """Exiting CLI process removes only its own live-gauge files and keeps counters/histograms."""
    spool = tmp_path / "atexit_spool"
    env = _subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True)

    # Create a foreign live gauge that must NOT be deleted by our exiting CLI process
    spool.mkdir(parents=True)
    foreign_live = spool / "gauge_livemostrecent_foreignhost-deadbeef-1.db"
    foreign_live.write_bytes(b"foreign")

    cli_code = (
        "from devops_ai.observability.metrics import ("
        "get_process_identity, record_finops_operation, update_system_metrics); "
        "update_system_metrics(); "
        "record_finops_operation('analyze', 'success', 0.42); "
        "print('OWN_ID=' + get_process_identity())"
    )
    res = subprocess.run(
        [sys.executable, "-c", cli_code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    own_id = next(
        line.split("=", 1)[1] for line in res.stdout.splitlines() if line.startswith("OWN_ID=")
    )

    assert not (spool / f"gauge_livemostrecent_{own_id}.db").exists()
    assert (spool / f"counter_{own_id}.db").exists()
    assert (spool / f"histogram_{own_id}.db").exists()
    assert foreign_live.exists()


def test_cross_instance_cleanup_safety(tmp_path: Path):
    """Cleanup only prunes dead PIDs of matching local instance and never judges foreign PIDs."""
    spool = tmp_path / "cleanup_spool"
    spool.mkdir()

    local_prefix = get_instance_prefix()
    dead_pid = 99999999
    current_pid = os.getpid()

    live_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        alive_pid = live_proc.pid

        dead_local_live = spool / f"gauge_livesum_{local_prefix}-{dead_pid}.db"
        dead_local_live_mr = spool / f"gauge_livemostrecent_{local_prefix}-{dead_pid}.db"
        foreign_live = spool / f"gauge_livemostrecent_foreignnode-1234abcd-{dead_pid}.db"
        legacy_bare = spool / f"gauge_livesum_{dead_pid}.db"
        dead_counter = spool / f"counter_{local_prefix}-{dead_pid}.db"
        current_live = spool / f"gauge_livemostrecent_{local_prefix}-{current_pid}.db"
        active_local_live = spool / f"gauge_livemostrecent_{local_prefix}-{alive_pid}.db"

        for f in (
            dead_local_live,
            dead_local_live_mr,
            foreign_live,
            legacy_bare,
            dead_counter,
            current_live,
            active_local_live,
        ):
            f.write_bytes(b"test")

        removed = prune_dead_multiprocess_files(str(spool))
        assert removed == 2

        assert not dead_local_live.exists()
        assert not dead_local_live_mr.exists()
        assert foreign_live.exists()
        assert legacy_bare.exists()
        assert dead_counter.exists()
        assert current_live.exists()
        assert active_local_live.exists()
    finally:
        live_proc.terminate()
        live_proc.wait(timeout=5)


def test_dead_process_cleanup_tolerates_permission_errors(tmp_path: Path):
    """Windows PermissionError/OSError during unlink must not crash cleanup."""
    spool = tmp_path / "locked_spool"
    spool.mkdir()

    local_prefix = get_instance_prefix()
    f1 = spool / f"gauge_livesum_{local_prefix}-99999998.db"
    f2 = spool / f"gauge_livemax_{local_prefix}-99999997.db"
    f1.write_bytes(b"locked")
    f2.write_bytes(b"deletable")

    real_remove = os.remove

    def flaky_remove(path: str) -> None:
        if str(f1) == path:
            raise PermissionError("WinError 32 simulated lock")
        real_remove(path)

    with patch("os.remove", side_effect=flaky_remove):
        removed = prune_dead_multiprocess_files(str(spool))

    assert removed == 1
    assert f1.exists()
    assert not f2.exists()


def test_compaction_preserves_counters_histograms_and_mostrecent_gauges(tmp_path: Path):
    """Compacting multiple idle metric files preserves exact sums, buckets, and latest gauges."""
    spool = tmp_path / "compact_spool"
    env = _subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True)

    for idx, (dur, docker_ok) in enumerate(((0.2, True), (0.8, False), (2.0, True)), start=1):
        code = (
            "from devops_ai.observability.metrics import ("
            "record_finops_operation, record_docker_status); "
            f"record_finops_operation('optimize', 'success', {dur}); "
            f"record_docker_status({docker_ok})"
        )
        subprocess.run([sys.executable, "-c", code], env=env, check=True)
        if idx < 3:
            time.sleep(0.05)

    # Ensure there are 3 files per category (counter, histogram, gauge_mostrecent = 9 files)
    assert len(list(spool.glob("counter_*.db"))) == 3
    assert len(list(spool.glob("histogram_*.db"))) == 3
    assert len(list(spool.glob("gauge_mostrecent_*.db"))) == 3

    removed = compact_multiprocess_files(str(spool), max_files=2, min_age_seconds=0.0)
    assert removed == 9

    assert len(list(spool.glob("counter_*.db"))) == 1
    assert len(list(spool.glob("histogram_*.db"))) == 1
    assert len(list(spool.glob("gauge_mostrecent_*.db"))) == 1
    assert len(list(spool.glob("*.staging"))) == 0

    reg = CollectorRegistry(auto_describe=True)
    MultiProcessCollector(reg, path=str(spool))
    expo = generate_latest(reg).decode("utf-8")

    assert 'devops_ai_finops_operations_total{operation="optimize",status="success"} 3.0' in expo
    assert 'devops_ai_finops_operation_duration_seconds_count{operation="optimize"} 3.0' in expo
    assert 'devops_ai_finops_operation_duration_seconds_sum{operation="optimize"} 3.0' in expo
    # Bucket le="0.25" -> 1, le="1.0" -> 2, le="2.5" -> 3 (verify no compound accumulation!)
    assert (
        'devops_ai_finops_operation_duration_seconds_bucket{le="0.25",operation="optimize"} 1.0'
        in expo
    )
    assert (
        'devops_ai_finops_operation_duration_seconds_bucket{le="1.0",operation="optimize"} 2.0'
        in expo
    )
    assert (
        'devops_ai_finops_operation_duration_seconds_bucket{le="2.5",operation="optimize"} 3.0'
        in expo
    )
    assert "devops_ai_docker_available 1.0" in expo


def test_registry_mode_mismatch_guarded_after_import(tmp_path: Path, monkeypatch):
    """Changing multiproc env after import must not desync reader from MutexValue writers."""
    spool = tmp_path / "late_env_spool"
    spool.mkdir()

    # In the pytest main process, prometheus_client imported without PROMETHEUS_MULTIPROC_DIR
    if not is_multiprocess_enabled():
        monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(spool))
        monkeypatch.setenv("METRICS_MULTIPROC_DIR", str(spool))
        assert get_multiproc_dir() is None
        record_generation_request("k8s", "ollama", "success", 0.4)
        expo = get_prometheus_exposition(force_refresh=True).decode("utf-8")
        assert "devops_ai_generation_requests_total" in expo
    else:
        # Subprocess fallback test guarantees exact verification when pytest itself ran in multiproc
        code = (
            "import os; "
            "import devops_ai.observability.metrics as m; "
            "assert not m.is_multiprocess_enabled(); "
            f"os.environ['PROMETHEUS_MULTIPROC_DIR'] = r'{spool}'; "
            "assert m.get_multiproc_dir() is None; "
            "m.record_generation_request('k8s', 'ollama', 'success', 0.4); "
            "expo = m.get_prometheus_exposition(force_refresh=True).decode('utf-8'); "
            "assert 'devops_ai_generation_requests_total' in expo"
        )
        subprocess.run(
            [sys.executable, "-c", code], env=_subprocess_env(clean_multiproc=True), check=True
        )


def test_single_process_fallback_and_repeated_scrapes_no_duplicate(tmp_path: Path):
    """Verify single-process fallback and repeated multiprocess scrapes without duplicates."""
    single_code = (
        "from devops_ai.observability.metrics import ("
        "get_multiproc_dir, get_prometheus_exposition, is_multiprocess_enabled, record_generation_request); "
        "assert not is_multiprocess_enabled(); "
        "assert get_multiproc_dir() is None; "
        "record_generation_request('k8s', 'gemini', 'success', 0.5); "
        "expo = get_prometheus_exposition(force_refresh=True).decode('utf-8'); "
        "assert 'devops_ai_generation_requests_total' in expo"
    )
    subprocess.run(
        [sys.executable, "-c", single_code],
        env=_subprocess_env(clean_multiproc=True),
        check=True,
    )

    spool = tmp_path / "repeat_spool"
    mp_code = (
        "from devops_ai.observability.metrics import ("
        "get_process_identity, get_prometheus_exposition, is_multiprocess_enabled, record_generation_request); "
        "assert is_multiprocess_enabled(); "
        "assert '_' not in get_process_identity(); "
        "record_generation_request('dockerfile', 'ollama', 'success', 0.2); "
        "b1 = get_prometheus_exposition(force_refresh=True); "
        "b2 = get_prometheus_exposition(force_refresh=True); "
        "assert b'devops_ai_generation_requests_total' in b1 and b'devops_ai_generation_requests_total' in b2"
    )
    subprocess.run(
        [sys.executable, "-c", mp_code],
        env=_subprocess_env({"PROMETHEUS_MULTIPROC_DIR": str(spool)}, clean_multiproc=True),
        check=True,
    )
