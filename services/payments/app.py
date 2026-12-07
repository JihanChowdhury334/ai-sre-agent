"""Payments service: records a charge for an order."""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from shopkit.app import Service, chaos_tick, create_app
from shopkit.config import Settings


class Charge(BaseModel):
    order_id: int
    amount: float = Field(gt=0)


def register(app: FastAPI, svc: Service) -> None:
    svc.db.execute(
        "CREATE TABLE IF NOT EXISTS payments (id SERIAL PRIMARY KEY, order_id INT NOT NULL, "
        "amount NUMERIC(10,2) NOT NULL, created_at TIMESTAMPTZ DEFAULT now())"
    )

    @app.post("/payments", status_code=201)
    def charge(body: Charge):
        chaos_tick(svc)
        row = svc.db.execute(
            "INSERT INTO payments (order_id, amount) VALUES (%s, %s) RETURNING id",
            (body.order_id, body.amount), fetch="one",
        )
        return {"id": row[0], "order_id": body.order_id, "status": "captured"}

    @app.get("/payments/{payment_id}")
    def get_payment(payment_id: int):
        chaos_tick(svc)
        row = svc.db.execute("SELECT id, order_id, amount FROM payments WHERE id = %s", (payment_id,), fetch="one")
        if row is None:
            raise HTTPException(status_code=404, detail="payment not found")
        return {"id": row[0], "order_id": row[1], "amount": float(row[2])}


app = create_app(Settings(service="payments"), register)
