"""Users service: looks up customers. Orders calls it to validate a user before charging."""
from fastapi import FastAPI, HTTPException

from shopkit.app import Service, chaos_tick, create_app
from shopkit.config import Settings


def register(app: FastAPI, svc: Service) -> None:
    svc.db.execute("CREATE TABLE IF NOT EXISTS users (id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL)")
    if svc.db.execute("SELECT count(*) FROM users", fetch="one")[0] == 0:
        for i in range(1, 201):
            svc.db.execute("INSERT INTO users (name, email) VALUES (%s, %s)", (f"user{i}", f"user{i}@example.com"))

    @app.get("/users/{user_id}")
    def get_user(user_id: int):
        chaos_tick(svc)
        row = svc.db.execute("SELECT id, name, email FROM users WHERE id = %s", (user_id,), fetch="one")
        if row is None:
            raise HTTPException(status_code=404, detail="user not found")
        return {"id": row[0], "name": row[1], "email": row[2]}


app = create_app(Settings(service="users"), register)
