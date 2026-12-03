"""Champs personnalisés sur établissements, opportunités, produits et contacts.

  - GET    /api/custom-fields?entity=establishment     définitions actives
  - POST   /api/custom-fields                          (manager)
  - PATCH  /api/custom-fields/{fid}                    (manager)
  - DELETE /api/custom-fields/{fid}                    archive ; les valeurs restent
  - PUT    /api/custom-fields/values/{entity}/{oid}    enregistre des valeurs typées
  - GET    /api/custom-fields/values/{entity}/{oid}

Les valeurs vivent sur l'objet lui-même, sous `custom_fields.<clé>`, ce qui
les rend exportables et filtrables sans jointure.
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

ENTITIES = {
    "establishment": "establishments",
    "deal": "deals",
    "product": "products",
    "contact": "contacts_v2",
}
FieldType = Literal["text", "number", "date", "boolean", "select", "multiselect", "url"]
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_MAX_DEFS = 50


class FieldDefIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    entity: Literal["establishment", "deal", "product", "contact"]
    key: str
    label: str = Field(min_length=1, max_length=80)
    type: FieldType = "text"
    options: List[str] = []
    required: bool = False
    help: Optional[str] = Field(default="", max_length=200)
    position: int = 0


class FieldDefPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    label: Optional[str] = Field(default=None, min_length=1, max_length=80)
    options: Optional[List[str]] = None
    required: Optional[bool] = None
    help: Optional[str] = Field(default=None, max_length=200)
    position: Optional[int] = None
    active: Optional[bool] = None


class ValuesIn(BaseModel):
    values: Dict[str, Any]


def coerce_value(defn: dict, value: Any) -> Any:
    """Convertit et valide une valeur selon son type. Lève ValueError."""
    t = defn["type"]
    label = defn["label"]
    if value is None or value == "" or value == []:
        if defn.get("required"):
            raise ValueError(f"« {label} » est obligatoire")
        return None
    if t == "text":
        v = str(value).strip()
        if len(v) > 2000:
            raise ValueError(f"« {label} » : 2000 caractères maximum")
        return v
    if t == "number":
        try:
            return float(str(value).replace(",", "."))
        except ValueError:
            raise ValueError(f"« {label} » doit être un nombre")
    if t == "date":
        try:
            return date.fromisoformat(str(value)[:10]).isoformat()
        except ValueError:
            raise ValueError(f"« {label} » doit être une date AAAA-MM-JJ")
    if t == "boolean":
        if isinstance(value, bool):
            return value
        if str(value).lower() in ("true", "1", "oui", "yes"):
            return True
        if str(value).lower() in ("false", "0", "non", "no"):
            return False
        raise ValueError(f"« {label} » doit être oui ou non")
    if t == "select":
        if value not in defn.get("options", []):
            raise ValueError(f"« {label} » : valeur hors liste")
        return value
    if t == "multiselect":
        vals = value if isinstance(value, list) else [value]
        bad = [v for v in vals if v not in defn.get("options", [])]
        if bad:
            raise ValueError(f"« {label} » : valeurs hors liste {bad}")
        return list(dict.fromkeys(vals))
    if t == "url":
        v = str(value).strip()
        p = urlparse(v)
        if p.scheme not in ("http", "https") or not p.netloc:
            raise ValueError(f"« {label} » doit être une adresse web")
        return v
    raise ValueError(f"Type inconnu : {t}")


def build_router(deps: SimpleNamespace) -> APIRouter:
    """deps : db, get_current_user, now_iso, audit_log."""
    router = APIRouter()
    db = deps.db

    def _require_manager(user):
        if user["role"] != "manager":
            raise HTTPException(403, "Manager only")

    def _clean_options(opts: List[str]) -> List[str]:
        out = list(dict.fromkeys(o.strip() for o in opts if o and o.strip()))
        if len(out) > 100:
            raise HTTPException(422, "100 options maximum")
        return out

    async def _active_defs(entity: str) -> List[dict]:
        return await db.custom_field_defs.find(
            {"entity": entity, "active": True}, {"_id": 0}
        ).sort([("position", 1), ("label", 1)]).to_list(_MAX_DEFS * 2)

    async def _get_object(entity: str, oid: str, user: dict) -> dict:
        if entity not in ENTITIES:
            raise HTTPException(404, "Entité inconnue")
        obj = await getattr(db, ENTITIES[entity]).find_one({"id": oid}, {"_id": 0, "id": 1, "assigned_to": 1,
                                                                        "owner_id": 1, "agent_id": 1,
                                                                        "custom_fields": 1})
        if not obj:
            raise HTTPException(404, "Objet introuvable")
        if user["role"] != "manager" and entity in ("establishment", "deal"):
            mine = {obj.get("assigned_to"), obj.get("owner_id"), obj.get("agent_id")}
            if user["id"] not in mine and obj.get("assigned_to") is not None:
                raise HTTPException(404, "Objet introuvable")
        return obj

    @router.get("/custom-fields")
    async def list_defs(entity: Optional[str] = None, include_archived: bool = False,
                        user=Depends(deps.get_current_user)):
        q: dict = {}
        if entity:
            if entity not in ENTITIES:
                raise HTTPException(422, "Entité inconnue")
            q["entity"] = entity
        if not include_archived:
            q["active"] = True
        return await db.custom_field_defs.find(q, {"_id": 0}).sort([("entity", 1), ("position", 1)]).to_list(500)

    @router.post("/custom-fields")
    async def create_def(data: FieldDefIn, user=Depends(deps.get_current_user)):
        _require_manager(user)
        key = data.key.strip().lower()
        if not _KEY_RE.match(key):
            raise HTTPException(422, "Clé : minuscules, chiffres et _ ; commence par une lettre ; 40 caractères max")
        if await db.custom_field_defs.find_one({"entity": data.entity, "key": key}, {"_id": 0, "id": 1}):
            raise HTTPException(409, "Cette clé existe déjà pour cette entité")
        if await db.custom_field_defs.count_documents({"entity": data.entity, "active": True}) >= _MAX_DEFS:
            raise HTTPException(422, f"{_MAX_DEFS} champs actifs maximum par entité")
        options = _clean_options(data.options)
        if data.type in ("select", "multiselect") and not options:
            raise HTTPException(422, "Une liste demande au moins une option")
        doc = {
            "id": str(uuid.uuid4()), "org_id": user["org_id"], **data.model_dump(),
            "key": key, "options": options if data.type in ("select", "multiselect") else [],
            "active": True, "created_by": user["id"], "created_at": deps.now_iso(),
        }
        await db.custom_field_defs.insert_one(dict(doc))
        await deps.audit_log(user["id"], "custom_field_create", {"entity": data.entity, "key": key})
        doc.pop("_id", None)
        return doc

    @router.patch("/custom-fields/{fid}")
    async def update_def(fid: str, data: FieldDefPatch, user=Depends(deps.get_current_user)):
        _require_manager(user)
        d = await db.custom_field_defs.find_one({"id": fid}, {"_id": 0})
        if not d:
            raise HTTPException(404, "Champ introuvable")
        upd = data.model_dump(exclude_unset=True)
        if "options" in upd:
            upd["options"] = _clean_options(upd["options"])
            if d["type"] in ("select", "multiselect") and not upd["options"]:
                raise HTTPException(422, "Une liste demande au moins une option")
        if upd:
            await db.custom_field_defs.update_one({"id": fid}, {"$set": upd})
        return await db.custom_field_defs.find_one({"id": fid}, {"_id": 0})

    @router.delete("/custom-fields/{fid}")
    async def archive_def(fid: str, user=Depends(deps.get_current_user)):
        _require_manager(user)
        res = await db.custom_field_defs.update_one({"id": fid}, {"$set": {"active": False}})
        if res.matched_count == 0:
            raise HTTPException(404, "Champ introuvable")
        return {"ok": True}

    @router.get("/custom-fields/values/{entity}/{oid}")
    async def get_values(entity: str, oid: str, user=Depends(deps.get_current_user)):
        obj = await _get_object(entity, oid, user)
        defs = await _active_defs(entity)
        values = obj.get("custom_fields") or {}
        return {"fields": [{**d, "value": values.get(d["key"])} for d in defs]}

    @router.put("/custom-fields/values/{entity}/{oid}")
    async def set_values(entity: str, oid: str, data: ValuesIn, user=Depends(deps.get_current_user)):
        obj = await _get_object(entity, oid, user)
        defs = {d["key"]: d for d in await _active_defs(entity)}
        unknown = [k for k in data.values if k not in defs]
        if unknown:
            raise HTTPException(422, f"Champs inconnus : {', '.join(unknown)}")
        sets, unsets, errors = {}, {}, []
        for key, defn in defs.items():
            if key not in data.values:
                continue  # « obligatoire » interdit de vider, pas d'omettre
            try:
                v = coerce_value(defn, data.values[key])
            except ValueError as e:
                errors.append(str(e))
                continue
            if v is None:
                unsets[f"custom_fields.{key}"] = ""
            else:
                sets[f"custom_fields.{key}"] = v
        if errors:
            raise HTTPException(422, {"detail": "Valeurs invalides", "problems": errors})
        upd: dict = {}
        if sets:
            upd["$set"] = {**sets, "updated_at": deps.now_iso()}
        if unsets:
            upd["$unset"] = unsets
        if upd:
            await getattr(db, ENTITIES[entity]).update_one({"id": oid}, upd)
        fresh = await getattr(db, ENTITIES[entity]).find_one({"id": oid}, {"_id": 0, "custom_fields": 1})
        return {"custom_fields": (fresh or {}).get("custom_fields") or {}}

    return router
