"""Orders service: the front door. Validates the user, saves the order, then charges it through payments."""
import logging

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from shopkit.app import Service, chaos_tick, create_app
from shopkit.config import Settings
from shopkit.logs import log


class NewOrder(BaseModel):
    user_id: int
    amount: float = Field(gt=0)


def register(app: FastAPI, svc: Service) -> None:
    svc.db.execute(
        "CREATE TABLE IF NOT EXISTS orders (id SERIAL PRIMARY KEY, user_id INT NOT NULL, amount NUMERIC(10,2) NOT NULL, "
        "status TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT now())"
    )
    client = httpx.Client(timeout=2.0)

    def call(target: str, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            resp = client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            svc.downstream.labels(target, "error").inc()
            log(svc.logger, logging.ERROR, f"call to {target} failed", target=target, error=f"{type(exc).__name__}: {exc}")
            raise HTTPException(status_code=502, detail=f"{target} unreachable") from exc
        if resp.status_code >= 500:
            svc.downstream.labels(target, "error").inc()
            log(svc.logger, logging.ERROR, f"{target} returned {resp.status_code}", target=target, status=resp.status_code)
            raise HTTPException(status_code=502, detail=f"{target} error")
        svc.downstream.labels(target, "ok").inc()
        return resp

    @app.post("/orders", status_code=201)
    def create_order(body: NewOrder):
        chaos_tick(svc)
        user = call("users", "GET", f"{svc.settings.users_url}/users/{body.user_id}")
        if user.status_code == 404:
            raise HTTPException(status_code=404, detail="user not found")
        order_id = svc.db.execute(
            "INSERT INTO orders (user_id, amount, status) VALUES (%s, %s, 'pending') RETURNING id",
            (body.user_id, body.amount), fetch="one",
        )[0]
        call("payments", "POST", f"{svc.settings.payments_url}/payments", json={"order_id": order_id, "amount": body.amount})
        svc.db.execute("UPDATE orders SET status = 'paid' WHERE id = %s", (order_id,))
        return {"id": order_id, "status": "paid"}

    @app.get("/orders/{order_id}")
    def get_order(order_id: int):
        chaos_tick(svc)
        row = svc.db.execute("SELECT id, user_id, amount, status FROM orders WHERE id = %s", (order_id,), fetch="one")
        if row is None:
            raise HTTPException(status_code=404, detail="order not found")
        return {"id": row[0], "user_id": row[1], "amount": float(row[2]), "status": row[3]}


app = create_app(Settings(service="orders"), register)
