"""Scénario de relance des impayés, calculé depuis l'échéance réelle.

    échéance = date de commande + délai de paiement du client
               (à défaut, délai par défaut de l'organisation)

Une étape se déclenche quand `jours depuis l'échéance >= décalage` (un
décalage négatif = avant l'échéance). Si plusieurs étapes sont dues d'un coup
(premier passage, cron interrompu), seule la plus avancée part : le client ne
reçoit jamais trois relances le même jour. Une étape déjà envoyée, ou dépassée
par une étape plus avancée déjà envoyée, ne repart pas.

Fonctions pures, testables sans FastAPI ni base de données.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Mapping, Optional

from analytics.aged_balance import _parse_date, remaining_due

DEFAULT_STEPS = [
    {"offset_days": -3, "label": "Rappel avant échéance",
     "subject": "Échéance du {{echeance}} : {{montant}}",
     "body": "Bonjour {{client}},\n\nPetit rappel : votre commande du {{date_commande}} ({{montant}}) "
             "arrive à échéance le {{echeance}}. Si le règlement est déjà parti, merci de ne pas tenir compte de ce message."},
    {"offset_days": 7, "label": "Relance amicale",
     "subject": "Règlement en attente : {{montant}}",
     "body": "Bonjour {{client}},\n\nSauf erreur de notre part, votre commande du {{date_commande}} ({{montant}}) "
             "n'est pas encore réglée. Elle était due le {{echeance}}, il y a {{jours}} jours."},
    {"offset_days": 15, "label": "Relance ferme",
     "subject": "Deuxième relance : {{montant}} en retard de {{jours}} jours",
     "body": "Bonjour {{client}},\n\nMalgré notre précédent message, la commande du {{date_commande}} ({{montant}}) "
             "reste impayée {{jours}} jours après son échéance. Merci de procéder au règlement sous huit jours."},
    {"offset_days": 30, "label": "Dernier rappel",
     "subject": "Dernier rappel avant recouvrement : {{montant}}",
     "body": "Bonjour {{client}},\n\nLa commande du {{date_commande}} ({{montant}}) est impayée depuis {{jours}} jours. "
             "Sans règlement de votre part, nous serons contraints d'engager une procédure de recouvrement."},
]

DEFAULT_CONFIG = {
    "enabled": False,
    "channel": "email",          # email | sms
    "max_days_overdue": 90,      # au-delà, plus de relance automatique
    "min_amount": 1.0,           # pas de relance pour un reste dû inférieur
    "steps": DEFAULT_STEPS,
}

PLACEHOLDERS = ("client", "montant", "echeance", "jours", "date_commande", "lien")


def due_date(order: Mapping, client: Mapping, default_terms_days: int) -> Optional[date]:
    ordered_on = _parse_date(order.get("created_at"))
    if ordered_on is None:
        return None
    terms = (client or {}).get("payment_terms_days") or default_terms_days
    return ordered_on + timedelta(days=int(terms))


def pick_step(days_from_due: int, steps: Iterable[Mapping], sent_offsets: Iterable[int],
              max_days_overdue: int) -> Optional[Mapping]:
    """Étape à envoyer maintenant, ou None."""
    if days_from_due > max_days_overdue:
        return None
    ordered = sorted(steps, key=lambda s: int(s["offset_days"]))
    eligible = [s for s in ordered if days_from_due >= int(s["offset_days"])]
    if not eligible:
        return None
    step = eligible[-1]
    sent = {int(x) for x in sent_offsets}
    if any(o >= int(step["offset_days"]) for o in sent):
        return None
    return step


def plan(orders: Iterable[Mapping], clients: Mapping[str, Mapping], config: Mapping,
         default_terms_days: int, today: date) -> list[dict]:
    """Relances à envoyer aujourd'hui : une entrée par commande concernée."""
    out = []
    for o in orders:
        amount = remaining_due(o)
        if amount < float(config.get("min_amount") or 0) or amount <= 0:
            continue
        client = clients.get(o.get("client_id")) or {}
        if client.get("dunning_paused"):
            continue
        due = due_date(o, client, default_terms_days)
        if due is None:
            continue
        days = (today - due).days
        sent = [int(k) for k in ((o.get("dunning") or {}).get("sent") or {}).keys()]
        step = pick_step(days, config.get("steps") or [], sent, int(config.get("max_days_overdue") or 90))
        if step:
            out.append({"order": o, "client": client, "step": step, "amount": round(amount, 2),
                        "due_date": due.isoformat(), "days_from_due": days})
    return out


def _fr_date(iso: str) -> str:
    d = _parse_date(iso)
    return d.strftime("%d/%m/%Y") if d else ""


def render(template: str, values: Mapping[str, str]) -> str:
    out = template
    for k in PLACEHOLDERS:
        out = out.replace("{{" + k + "}}", str(values.get(k, "")))
    return out


def values_for(item: Mapping, link: str = "") -> dict:
    o, c = item["order"], item["client"]
    return {
        "client": c.get("contact_name") or c.get("name") or o.get("client_name") or "",
        "montant": f"{item['amount']:.2f} €".replace(".", ","),
        "echeance": _fr_date(item["due_date"]),
        "jours": str(max(0, item["days_from_due"])),
        "date_commande": _fr_date(o.get("created_at")),
        "lien": link,
    }


def validate_steps(steps: list) -> list:
    """Nettoie et vérifie les étapes saisies. Lève ValueError."""
    if not 1 <= len(steps) <= 8:
        raise ValueError("Entre 1 et 8 étapes")
    seen = set()
    clean = []
    for s in steps:
        off = int(s.get("offset_days"))
        if not -30 <= off <= 365:
            raise ValueError("Décalage entre -30 et 365 jours")
        if off in seen:
            raise ValueError(f"Deux étapes au même décalage ({off} j)")
        seen.add(off)
        body = str(s.get("body") or "").strip()
        if not body or len(body) > 3000:
            raise ValueError("Message vide ou trop long (3000 caractères max)")
        clean.append({"offset_days": off, "label": str(s.get("label") or f"J{off:+d}")[:60],
                      "subject": str(s.get("subject") or "Relance de paiement")[:150], "body": body})
    return sorted(clean, key=lambda s: s["offset_days"])
