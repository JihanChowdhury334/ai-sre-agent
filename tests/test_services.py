"""Integration tests for the shop services and their chaos/admin endpoints."""
import httpx
import pytest

from stack import ADMIN_TOKEN, OPS_TOKEN, SERVICES, admin, base_url


@pytest.fixture(autouse=True)
def clean(stack):
    for s in SERVICES:
        admin(s, "POST", "/admin/reset")
    yield
    for s in SERVICES:
        admin(s, "POST", "/admin/reset")


def test_order_flow_hits_all_services():
    r = httpx.post(f"{base_url('orders')}/orders", json={"user_id": 7, "amount": 3.5})
    assert r.status_code == 201
    order = httpx.get(f"{base_url('orders')}/orders/{r.json()['id']}").json()
    assert order["status"] == "paid" and order["user_id"] == 7
    assert httpx.post(f"{base_url('orders')}/orders", json={"user_id": 99999, "amount": 1}).status_code == 404


def test_metrics_exposed():
    text = httpx.get(f"{base_url('payments')}/metrics").text
    for name in ("http_requests_total", "http_request_duration_seconds_bucket", "db_pool_in_use",
                 "process_resident_memory_bytes", "app_info"):
        assert name in text


def test_ops_token_cannot_touch_chaos():
    h = {"x-admin-token": OPS_TOKEN}
    assert httpx.get(f"{base_url('users')}/admin/chaos", headers=h).status_code == 401
    assert httpx.post(f"{base_url('users')}/admin/chaos", headers=h, json={"fault": "cpu_hog"}).status_code == 401
    assert httpx.post(f"{base_url('users')}/admin/restart", headers=h).status_code == 200


def test_unknown_fault_rejected():
    r = httpx.post(f"{base_url('users')}/admin/chaos", headers={"x-admin-token": ADMIN_TOKEN}, json={"fault": "nope"})
    assert r.status_code == 400


def test_bad_deploy_needs_rollback_not_restart():
    admin("payments", "POST", "/admin/chaos", {"fault": "bad_deploy", "params": {"error_rate": 1.0}})
    assert httpx.post(f"{base_url('payments')}/payments", json={"order_id": 1, "amount": 1}).status_code == 500
    admin("payments", "POST", "/admin/restart")
    assert httpx.post(f"{base_url('payments')}/payments", json={"order_id": 1, "amount": 1}).status_code == 500
    admin("payments", "POST", "/admin/rollback")
    assert httpx.post(f"{base_url('payments')}/payments", json={"order_id": 1, "amount": 1}).status_code == 201
    assert httpx.get(f"{base_url('payments')}/health").json()["version"] == "v1.4.2"


def test_conn_leak_exhausts_pool_and_restart_frees_it():
    admin("users", "POST", "/admin/chaos", {"fault": "db_conn_leak"})
    codes = [httpx.get(f"{base_url('users')}/users/1", timeout=5).status_code for _ in range(6)]
    assert codes[:4] == [200] * 4 and 500 in codes
    assert admin("users", "POST", "/admin/restart")["released_connections"] >= 4
    assert httpx.get(f"{base_url('users')}/users/1").status_code == 200


def test_unavailable_breaks_metrics_and_upstream():
    admin("users", "POST", "/admin/chaos", {"fault": "unavailable"})
    assert httpx.get(f"{base_url('users')}/metrics").status_code == 503
    assert httpx.post(f"{base_url('orders')}/orders", json={"user_id": 1, "amount": 1}).status_code == 502


def test_reset_restores_stable_version():
    admin("orders", "POST", "/admin/deploy", {"version": "v1.4.3"})
    assert httpx.get(f"{base_url('orders')}/health").json()["version"] == "v1.4.3"
    admin("orders", "POST", "/admin/reset")
    assert httpx.get(f"{base_url('orders')}/health").json()["version"] == "v1.4.2"


def test_fractional_memory_leak_chunk_does_not_break_requests():
    admin("users", "POST", "/admin/chaos", {"fault": "memory_leak", "params": {"chunk_mb": 0.25}})
    assert all(httpx.get(f"{base_url('users')}/users/1").status_code == 200 for _ in range(5))
