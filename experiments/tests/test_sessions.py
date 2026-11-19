from __future__ import annotations

import json

from conftest import Rig, one_run_matrix

from agri_common.sync import forwarder_client_id

from agri_exp import sessions

OLD_RESULT = {"msg_id": "older-run.vs-edge1-0000.1", "arch": "fog", "profile": "good", "devices": 10, "t_sensor": 1790000000.0, "t_decision": 1790000000.1, "t_actuator": 1790000000.2}


class NoPurge:
    def purge(self):
        return {"protocol": sessions.PROTOCOL, "clean_session": True, "client_ids": [], "brokers": {}, "problems": []}


def broker(rig, name):
    return rig.brokers[rig.env.brokers[name].host]


def service_session(rig, name, client_id, topic):
    received = []
    client = broker(rig, name).client(client_id, clean_session=False)
    client.subscribe(topic, 1, lambda topic, payload: received.append((topic, payload)))
    client.start()
    return client, received


def leave_backlog(rig):
    command_client, _ = service_session(rig, "cloud", "gateway-fog-up", "agri/cmd/#")
    command_client.stop()
    broker(rig, "fog").inject("agri/results/fog", OLD_RESULT)
    broker(rig, "cloud").inject("agri/results/fog", OLD_RESULT)
    broker(rig, "cloud").inject("agri/cmd/edge1", {"msg_id": "older-run.vs-edge1-0000.1", "action": "irrigate"})
    return command_client


def run(rig, matrix, purge=None):
    orchestrator = rig.orchestrator(matrix)
    if purge is not None:
        orchestrator.purge = purge
    condition = matrix.conditions[0]
    status = orchestrator.run_one(condition, 1)
    run_dir = rig.campaign_dir / condition.run_id
    return status, json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))


def test_client_ids_cover_devices_gateways_decisions_and_the_orchestrator(rig):
    ids = sessions.client_ids(rig.env)
    for edge in rig.env.edges:
        assert {f"vsensors-{edge}", f"gateway-{edge}", f"gateway-{edge}-up", f"decision-{edge}"} <= set(ids)
    for node in ("fog", "cloud"):
        assert {f"gateway-{node}", f"gateway-{node}-up", f"decision-{node}", f"orchestrator-{node}"} <= set(ids)
    assert not [client_id for client_id in ids if client_id.startswith(("monitor-", "nodewatch-")) or "hub" in client_id]
    assert len(ids) == len(set(ids))


def test_messages_queued_after_a_run_are_not_delivered_in_the_next(rig):
    first, _ = run(rig, one_run_matrix(arch=["fog"]))
    assert first == "ok"
    command_client = leave_backlog(rig)
    assert rig.testbed.broker_gauges("fog")["broker_store_messages_count"] > rig.testbed.retained
    assert rig.testbed.broker_gauges("cloud")["broker_store_messages_count"] > rig.testbed.retained
    assert len(broker(rig, "cloud").sessions["orchestrator-cloud"].offline) > 0

    status, meta = run(rig, one_run_matrix(arch=["cloud"]))
    assert status == "ok"
    assert meta["messages"]["foreign_run"] == 0
    purge = meta["session_purge"]
    assert purge["status"] == "pass"
    assert purge["purge"]["protocol"] == "MQTT 3.1.1" and purge["purge"]["clean_session"] is True
    for name in ("fog", "cloud"):
        assert purge["purge"]["brokers"][name]["failed"] == []
        assert purge["queues"]["brokers"][name]["queued"] == 0
        assert purge["queues"]["brokers"][name]["scraped_at"] >= purge["queues"]["fresh_after"]

    received = []
    command_client = broker(rig, "cloud").client("gateway-fog-up", clean_session=False)
    command_client.subscribe("agri/cmd/#", 1, lambda topic, payload: received.append(topic))
    command_client.start()
    assert received == []


def test_without_the_purge_the_backlog_arrives_and_the_run_is_invalid(rig):
    run(rig, one_run_matrix(arch=["fog"]))
    leave_backlog(rig)
    status, meta = run(rig, one_run_matrix(arch=["cloud"]), purge=NoPurge())
    assert meta["session_purge"]["status"] == "fail"
    assert status == "failed"
    assert "fog: 1 messages still stored besides the retained ones" in meta["error"]


def test_foreign_messages_make_the_run_invalid_even_after_a_clean_purge(rig):
    original_tick = rig.testbed.tick

    def tick_with_old_run():
        original_tick()
        if rig.testbed.fleet:
            broker(rig, "fog").inject("agri/results/fog", OLD_RESULT)

    rig.testbed.tick = tick_with_old_run
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert meta["session_purge"]["status"] == "pass"
    assert status == "invalid"
    assert meta["messages"]["foreign_run"] > 0
    assert f"{meta['messages']['foreign_run']} messages of another run arrived during this run (foreign_run)" in meta["error"]


def test_purge_connects_every_id_with_a_clean_session_only_in_the_reset_phase(rig):
    status, _, meta = rig.run_single(one_run_matrix(arch=["cloud"], outage_s=[30], store_forward=[True]))
    assert status == "ok"
    clean = [entry for entry in rig.connections if entry[3]]
    ids = sessions.client_ids(rig.env)
    for name in ("fog", "cloud"):
        host = rig.env.brokers[name].host
        assert [entry[2] for entry in clean if entry[1] == host] == ids
    assert {entry[0] for entry in clean} == {"reset"}
    assert all(not entry[3] for entry in rig.connections if entry[0] != "reset")


def test_store_and_forward_inside_a_run_survives_the_outage(tmp_path):
    rig = Rig(tmp_path)
    state = {}
    original = rig.on_phase

    def on_phase(run_id, phase, moment):
        original(run_id, phase, moment)
        if phase == "services":
            state["client"], state["received"] = service_session(rig, "cloud", "gateway-fog-up", "agri/cmd/#")
        elif phase == "outage":
            state["client"].drop()
            broker(rig, "cloud").inject("agri/cmd/edge1", {"msg_id": f"{run_id}.vs-edge1-0000.9", "action": "irrigate"})
            state["queued_during_outage"] = len(state["client"].offline)
        elif phase == "recovery":
            state["client"].reconnect()

    rig.on_phase = on_phase
    status, _, meta = rig.run_single(one_run_matrix(arch=["cloud"], outage_s=[30], store_forward=[True]))
    assert status == "ok"
    assert meta["session_purge"]["status"] == "pass"
    assert state["queued_during_outage"] == 1
    assert [topic for topic, _ in state["received"]] == ["agri/cmd/edge1"]
    assert state["client"].offline == type(state["client"].offline)()


def test_queue_left_after_the_purge_fails_the_run_before_the_services(rig):
    original = rig.testbed.broker_gauges

    def gauges(name):
        values = dict(original(name))
        if name == "cloud":
            values["broker_store_messages_count"] += 5
        return values

    rig.testbed.broker_gauges = gauges
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert meta["session_purge"]["status"] == "fail"
    assert meta["error"].endswith("broker sessions not empty before the services: cloud: 5 messages still stored besides the retained ones")
    assert "services" not in [phase for _, phase in rig.phases]


def test_stale_broker_metrics_leave_a_gap_after_polling(rig):
    rig.testbed.broker_metrics_lag_s = 3600.0
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert meta["session_purge"]["status"] == "unverified"
    assert {"kind": "session_queue_unverified", "detail": "fog: no broker metrics scraped after the purge; cloud: no broker metrics scraped after the purge"} in meta["gaps"]
    stamps = [query for query in rig.testbed.broker_queries if query.startswith("timestamp(")]
    assert len(stamps) == sessions.QUEUE_CHECK_ATTEMPTS


def test_other_persistent_sessions_are_only_a_warning(rig):
    stranger = broker(rig, "cloud").client("gateway-hub-up", clean_session=False)
    stranger.subscribe("agri/other/#", 1, lambda topic, payload: None)
    stranger.stop()
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert "broker sessions: cloud: 1 persistent sessions of other clients remain" in meta["warnings"]


def test_dry_run_prints_the_purge_and_connects_nothing(rig):
    rig.testbed.dry_run = True
    rig.orchestrator(one_run_matrix()).run_one(one_run_matrix().conditions[0], 1)
    assert not [entry for entry in rig.connections if entry[3]]
    assert [line for line in rig.output if "clean_session connect and disconnect" in line and "orchestrator-fog" in line]


def sync_backlog(rig):
    forwarder, _ = service_session(rig, "cloud", "gateway-fog-sync", "sync/#")
    forwarder.stop()
    edge_forwarder, _ = service_session(rig, "fog", "gateway-edge1-sync", "sync/#")
    edge_forwarder.stop()
    broker(rig, "cloud").inject("sync/event/vs-edge1-0000", {"sync_id": "result.older-run.vs-edge1-0000.1"})
    broker(rig, "fog").inject("sync/event/vs-edge1-0000", {"sync_id": "result.older-run.vs-edge1-0000.1"})


def test_client_ids_include_the_sync_forwarder_of_every_node(rig):
    ids = sessions.client_ids(rig.env)
    for node in (*rig.env.edges, "fog", "cloud"):
        assert forwarder_client_id(node) in ids
    assert forwarder_client_id("fog") == "gateway-fog-sync"
    assert len(ids) == len(set(ids))


def test_queues_of_sync_clients_are_purged_and_the_check_passes(rig):
    sync_backlog(rig)
    for name in ("fog", "cloud"):
        assert rig.testbed.broker_gauges(name)["broker_store_messages_count"] > rig.testbed.retained
    status, meta = run(rig, one_run_matrix(arch=["fog"]))
    assert status == "ok", meta["error"]
    purge = meta["session_purge"]
    assert purge["status"] == "pass"
    for name in ("fog", "cloud"):
        assert purge["purge"]["brokers"][name]["failed"] == []
        assert purge["queues"]["brokers"][name]["queued"] == 0
    assert "gateway-fog-sync" not in broker(rig, "cloud").sessions or not broker(rig, "cloud").sessions["gateway-fog-sync"].offline


def test_without_the_sync_ids_their_queues_fail_the_run(rig, monkeypatch):
    sync_backlog(rig)
    original = sessions.client_ids
    monkeypatch.setattr(sessions, "client_ids", lambda env: [client_id for client_id in original(env) if not client_id.endswith("-sync")])
    status, meta = run(rig, one_run_matrix(arch=["fog"]))
    assert status == "failed"
    assert "fog: 1 messages still stored besides the retained ones" in meta["error"]
    assert "cloud: 1 messages still stored besides the retained ones" in meta["error"]


def test_purging_sync_ids_without_sync_sessions_is_harmless(rig):
    assert not any(client_id.endswith("-sync") for broker_name in ("fog", "cloud") for client_id in broker(rig, broker_name).sessions)
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    purge = meta["session_purge"]
    assert purge["status"] == "pass"
    assert set(purge["purge"]["client_ids"]) >= {forwarder_client_id(node) for node in ("fog", "cloud", *rig.env.edges)}
    for name in ("fog", "cloud"):
        assert purge["purge"]["brokers"][name]["failed"] == []
        assert purge["queues"]["brokers"][name]["queued"] == 0

