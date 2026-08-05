"""End-to-end smoke test of the Prompt 3 chat additions."""
import asyncio, uuid
from httpx import ASGITransport, AsyncClient
from app.main import app
API = "/api/v1"

async def main() -> None:
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=transport, base_url="http://test", timeout=120) as c:
            email = f"chat-{uuid.uuid4().hex[:8]}@example.com"
            r = await c.post(f"{API}/auth/register", json={
                "email": email, "username": f"chat{uuid.uuid4().hex[:8]}", "password": "Str0ng!Passw0rd"})
            H = {"Authorization": f"Bearer {r.json()['data']['access_token']}"}

            r = await c.post(f"{API}/chat", headers=H, json={"message": "Name one Pakistani city. Reply with just the name."})
            if r.status_code != 200:
                print("chat ->", r.status_code, r.json()["meta"]["error"]); return
            d = r.json()["data"]
            conv = d["conversation_id"]; umsg = d["user_message"]["id"]
            print("POST /chat ->", r.status_code, "| reply:", d["message"]["content"][:40].replace("\n"," "))
            print("   model:", d["message"]["model"], "| latency_ms:", d["message"]["latency_ms"], "| tokens:", d["usage"]["total_tokens"])

            r = await c.get(f"{API}/chat/usage", headers=H)
            u = r.json()["data"]
            print("GET /chat/usage ->", r.status_code, "| requests:", u["requests"], "| tokens:", u["total_tokens"], "| est cost $", u["estimated_cost"], "| by_model:", u["by_model"])

            r = await c.post(f"{API}/chat/messages/{conv}/regenerate", headers=H, json={"temperature": 1.2})
            print("POST regenerate ->", r.status_code, "| new reply:", r.json()["data"]["message"]["content"][:40].replace("\n"," ") if r.status_code==200 else r.json()["meta"]["error"])

            r = await c.get(f"{API}/chat/messages/{conv}", headers=H)
            msgs = r.json()["data"]
            print("GET transcript ->", r.status_code, "| messages:", len(msgs))
            for m in msgs:
                mark = " [SUPERSEDED]" if m["superseded_by_id"] else ""
                print(f"   {m['role']:9} {m['content'][:32]!r}{mark}")

            r = await c.patch(f"{API}/chat/messages/{umsg}", headers=H, json={"content": "Name one Pakistani river. Reply with just the name."})
            print("PATCH edit message ->", r.status_code, "| new reply:", r.json()["data"]["message"]["content"][:40].replace("\n"," ") if r.status_code==200 else r.json()["meta"]["error"])

            r = await c.get(f"{API}/chat/messages/{conv}", headers=H)
            msgs = r.json()["data"]
            print("GET transcript after edit -> messages:", len(msgs))
            for m in msgs:
                mark = " [SUPERSEDED]" if m["superseded_by_id"] else ""
                ed = f" [EDITED x{len(m['previous_versions'])}]" if m["edited"] else ""
                print(f"   {m['role']:9} {m['content'][:32]!r}{ed}{mark}")

            r = await c.get(f"{API}/chat/search", headers=H, params={"q": "river"})
            hits = r.json()["data"]
            print("GET /chat/search?q=river ->", r.status_code, "| hits:", len(hits), "| titles:", {h["conversation_title"] for h in hits})

            r = await c.patch(f"{API}/chat/messages/{msgs[-1]['id']}", headers=H, json={"content": "nope"})
            print("PATCH edit an assistant reply ->", r.status_code, "|", r.json()["meta"]["error"]["code"])

asyncio.run(main())
