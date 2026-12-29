def test_dashboard_matches_frontend_contract(client):
    m = client.get("/api/v1/dashboard/metrics").json()
    assert set(m) >= {"total_logs", "total_alerts", "critical_alerts", "open_investigations",
                      "devices_monitored", "threat_score"}
    assert m["total_logs"] > 0 and m["total_alerts"] > 0


def test_logs_filter_and_search(client):
    page = client.get("/api/v1/logs", params={"source": "windows", "limit": 5}).json()
    assert page["total"] > 0 and all(x["source"] == "windows" for x in page["items"])
    hits = client.post("/api/v1/logs/search", json={"query": "mimikatz"}).json()
    assert hits["total"] >= 1


def test_alert_xai_graph_and_triage(client):
    alerts = client.get("/api/v1/alerts", params={"severity": "critical"}).json()["items"]
    assert alerts
    aid = alerts[0]["id"]
    xai = client.get(f"/api/v1/xai/explain/{aid}").json()
    assert xai["alert_id"] == aid and xai["features"]
    graph = client.get(f"/api/v1/correlation/graph/{aid}").json()
    assert graph["nodes"] and graph["edges"]
    inv = client.post(f"/api/v1/xai/investigate/{aid}", json={"question": "what happened?"}).json()
    assert inv["summary"]
    assert client.post(f"/api/v1/alerts/{aid}/acknowledge").json()["alert"]["status"] == "acknowledged"


def test_ingest_seals_chain_and_detects(client):
    line = "<34>Oct 11 22:14:15 web1 sshd[1]: Failed password for root from 45.155.205.10 port 22 ssh2"
    resp = client.post("/api/v1/ingest", json={"records": [line] * 8, "collector": "pytest"})
    assert resp.status_code == 200, resp.text
    res = resp.json()
    assert res["accepted"] == 8 and len(res["batch_hash"]) == 64
    assert res["alerts_created"] >= 1
    chain = client.get("/api/v1/evidence/custody/verify").json()
    assert chain["valid"] and not chain["broken_links"]


def test_cases_and_reports(client):
    aid = client.get("/api/v1/alerts", params={"limit": 1}).json()["items"][0]["id"]
    case = client.post("/api/v1/cases/", json={"title": "pytest", "description": "d", "alert_ids": [aid]}).json()
    cid = case["case"]["case_id"]
    assert client.post(f"/api/v1/cases/{cid}/notes", json={"content": "note"}).status_code == 200
    pdf = client.post("/api/v1/reports", json={"case_id": cid, "format": "pdf"})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_threat_map_assets_and_copilot(client):
    origins = client.get("/api/v1/threat-map/origins").json()
    assert origins and {"country", "iso2", "lat", "lng", "count", "sample_ip", "severity"} <= set(origins[0])
    assets = client.get("/api/v1/assets/affected").json()
    assert assets and {"hostname", "risk", "status", "last_seen"} <= set(assets[0])
    q = client.post("/api/v1/copilot/query", json={"question": "critical windows logs in the last 7 days"}).json()
    assert q["query"]["filters"] == {"source": ["windows"], "severity": ["critical"]}


def test_cases_mirrored_to_elasticsearch(client):
    from app.storage import get_repository

    cid = client.post("/api/v1/cases/", json={"title": "mirror", "description": "d"}).json()["case"]["case_id"]
    client.post(f"/api/v1/cases/{cid}/notes", json={"content": "n"})
    es = get_repository().es
    doc = es.es.get(index=es.prefix + "cases-spectralog", id=cid)["_source"]
    assert doc["title"] == "mirror" and len(doc["notes"]) == 1


def test_lime_sequence_and_last_night(client):
    aid = client.get("/api/v1/alerts", params={"limit": 1}).json()["items"][0]["id"]
    xai = client.get(f"/api/v1/xai/explain/{aid}", params={"refresh": True}).json()
    assert xai["lime"] and {"name", "weight"} <= set(xai["lime"][0])
    seq = client.get("/api/v1/alerts", params={"search": "Multi-stage attack sequence", "limit": 5}).json()
    assert seq["total"] >= 1
    q = client.post("/api/v1/copilot/query", json={"question": "Show suspicious activity from last night"}).json()
    assert q["query"]["start"] and q["query"]["end"] and q["query"]["filters"]["severity"]
