"""The housekeeping heartbeat republishes the live work count, not only ``updated_at``."""
import asyncio
import threading

import gateway.run as gateway_run
from gateway.status import read_runtime_status, write_runtime_status


class _Runner:
    """The count and the thread that read it; the publish itself is the real one."""

    live = 0
    _persist_active_agents = gateway_run.GatewayRunner._persist_active_agents

    def __init__(self):
        self.counted_on = []

    def _active_work_count(self):
        self.counted_on.append(threading.get_ident())
        return self.live

    def _running_agent_items(self):
        return []


def test_heartbeat_clears_a_count_left_by_finished_work(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    write_runtime_status(gateway_state="running", active_agents=1)  # published while a scheduled job ran
    runner = _Runner()

    async def tick():
        await asyncio.to_thread(gateway_run._housekeeping_runtime_heartbeat, runner, asyncio.get_running_loop())
        await asyncio.sleep(0)

    asyncio.run(tick())
    write_runtime_status(wait_timeout=5)
    assert read_runtime_status()["active_agents"] == 0
    assert runner.counted_on == [threading.get_ident()]  # counted on the loop's thread, not housekeeping's


def test_heartbeat_without_a_runner_only_stamps(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    write_runtime_status(gateway_state="running", active_agents=1)
    gateway_run._housekeeping_runtime_heartbeat(None, None)
    write_runtime_status(wait_timeout=5)
    assert read_runtime_status()["active_agents"] == 1
