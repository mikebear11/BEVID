"""Banc de test en mémoire : l'application FastAPI réelle sur une base simulée.

Aucun serveur ni MongoDB requis. `mongomock_motor` remplace le client Motor,
et le module privé `emergentintegrations` (IA) est remplacé par un bouchon :
les routes IA ne sont pas couvertes ici.

Lancer : pip install -r requirements-dev.txt
         pytest -c tests/inmem/pytest.ini tests/inmem
"""
import os
import sys
import types
import uuid

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://inmem")
os.environ.setdefault("DB_NAME", "bevid_test")
os.environ.setdefault("JWT_SECRET", "test-secret-inmem-0123456789abcdef-xyz")
os.environ.setdefault("BEVID_ENV", "test")

# Bouchon du module privé d'IA (absent de PyPI).
if "emergentintegrations" not in sys.modules:
    pkg = types.ModuleType("emergentintegrations")
    llm = types.ModuleType("emergentintegrations.llm")
    chat = types.ModuleType("emergentintegrations.llm.chat")

    class _Stub:
        def __init__(self, *a, **k):
            pass

        def __getattr__(self, name):
            def _f(*a, **k):
                return self
            return _f

    chat.LlmChat = _Stub
    chat.UserMessage = _Stub
    sys.modules.update({
        "emergentintegrations": pkg,
        "emergentintegrations.llm": llm,
        "emergentintegrations.llm.chat": chat,
    })

import motor.motor_asyncio  # noqa: E402
from mongomock_motor import AsyncMongoMockClient  # noqa: E402

motor.motor_asyncio.AsyncIOMotorClient = AsyncMongoMockClient

BACKEND = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="session")
def app():
    return server.app


@pytest.fixture(scope="session")
def run():
    """Exécute une coroutine sur une boucle dédiée."""
    import asyncio
    loop = asyncio.new_event_loop()
    yield loop.run_until_complete
    loop.close()


@pytest.fixture
def make_client(app, run):
    """Client HTTP authentifié par un vrai JWT, sur une org neuve exemptée de
    facturation (le paywall et le RBAC réels s'appliquent)."""

    def _factory(role="manager", org_id=None):
        org_id = org_id or f"org-{uuid.uuid4().hex[:8]}"
        uid = f"u-{uuid.uuid4().hex[:8]}"
        user = {
            "id": uid, "email": f"{uid}@test.local", "name": f"Test {role}",
            "role": role, "org_id": org_id, "created_at": server.now_iso(),
        }
        run(server.db_raw.users.insert_one(dict(user)))
        if not run(server.db_raw.organizations.find_one({"id": org_id})):
            run(server.db_raw.organizations.insert_one({
                "id": org_id, "name": "Org test", "plan": "entreprise",
                "status": "active", "billing_exempt": True, "created_at": server.now_iso(),
            }))
        c = TestClient(app)
        c.headers["Authorization"] = f"Bearer {server.create_token(uid, org_id)}"
        c.user = user
        return c

    return _factory


@pytest.fixture
def raw_db():
    return server.db_raw
