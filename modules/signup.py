"""Signup assistants: keep only what the page can act on (known service / module ids,
bounded text and item counts)."""

from agents.business_menu.catalog import MODULE_IDS as MENU_MODULE_IDS
from agents.service_finder.catalog import SERVICE_IDS as FINDER_SERVICE_IDS
from schemas.signup import BusinessMenuCategory, BusinessMenuItem, BusinessMenuResponse, ServiceFinderResponse


def _finder_response(result: dict, questions_left: int) -> ServiceFinderResponse:
    """Keeps only what the page can act on: known service ids, a bounded
    question with tappable options, and no question once the budget is spent."""
    reply = str(result.get("reply") or "").strip()[:400]
    status = result.get("status")
    service = result.get("service")
    if status == "recommend" and service in FINDER_SERVICE_IDS:
        alternatives = [a for a in result.get("alternatives") or [] if a in FINDER_SERVICE_IDS and a != service][:2]
        return ServiceFinderResponse(status="recommend", service=service, alternatives=alternatives, reply=reply)
    options = [str(o).strip()[:60] for o in result.get("options") or [] if str(o).strip()][:4]
    if status == "ask" and questions_left > 0 and reply and len(options) >= 2:
        return ServiceFinderResponse(status="ask", reply=reply, options=options)
    return ServiceFinderResponse(
        status="unsure",
        reply=reply if status == "unsure" and reply else "No estoy seguro de cuál te conviene. Elige el servicio que buscas:")


_MENU_MAX_ITEMS = 60


def _business_menu_response(result: dict) -> BusinessMenuResponse:
    """Keeps known module ids, bounded text and at most _MENU_MAX_ITEMS items."""
    categories: list[BusinessMenuCategory] = []
    budget = _MENU_MAX_ITEMS
    for c in result.get("categories") or []:
        if not isinstance(c, dict) or budget <= 0:
            continue
        items = []
        for it in c.get("items") or []:
            if budget <= 0 or not isinstance(it, dict) or not str(it.get("name") or "").strip():
                continue
            price = it.get("price")
            try:
                price = round(float(price), 2) if price is not None and float(price) >= 0 else None
            except (TypeError, ValueError):
                price = None
            items.append(BusinessMenuItem(name=str(it["name"]).strip()[:120], price=price))
            budget -= 1
        if items:
            categories.append(BusinessMenuCategory(name=str(c.get("name") or "General").strip()[:80], items=items))
    readable = bool(result.get("readable", bool(categories)))
    return BusinessMenuResponse(
        readable=readable,
        businessType=str(result.get("businessType") or "").strip()[:80],
        summary=str(result.get("summary") or "").strip()[:500],
        categories=categories if readable else [],
        itemCount=sum(len(c.items) for c in categories) if readable else 0,
        suggestedModules=[m for m in dict.fromkeys(result.get("suggestedModules") or []) if m in MENU_MODULE_IDS] if readable else [],
        questions=[str(q).strip()[:200] for q in (result.get("questions") or []) if str(q).strip()][:3] if readable else [],
    )
