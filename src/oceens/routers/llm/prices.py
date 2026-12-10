"""Price list of the LLM models (admin only). Amounts in euros.

Prices live in the database rather than hard-coded: they change with
the providers, and each deployment can plug in its own models.

Two components per price, added together at computation time:

- a flat fee per generation, entered as a range (the school's LLM costs 2 to
  5 cents "all included");
- a price per million tokens, for providers that bill by usage.

Since providers publish in dollars, the form accepts both currencies and
converts once and for all when saving: everything stored is
in euros.

No price is guessed: a model with no row here is reported as not
priceable by `oceens.services.llm_costs`, never estimated.
"""

from datetime import date

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import select

from oceens.core.database import SessionDep
from oceens.core.dependencies import templates
from oceens.models import LLMModelPrice, LLMProvider
from oceens.routers.llm._access import is_admin
from oceens.services.llm_costs import format_amount, format_cost
from oceens.core.settings_store import USD_TO_EUR_KEY, get_usd_to_eur, set_setting

backend_router = APIRouter(tags=["Backend"], prefix="/backend")


def _providers_by_id(session):
    """Providers indexed by identifier, to display their name."""
    return {
        provider.provider_id: provider
        for provider in session.exec(select(LLMProvider)).all()
    }


@backend_router.get("/llm/prices", response_class=HTMLResponse)
def backend_prices(request: Request, session: SessionDep):
    """Lists the price list, all providers together."""
    if not is_admin(request, session):
        return RedirectResponse(url="/")

    providers = _providers_by_id(session)
    prices = session.exec(select(LLMModelPrice).order_by(LLMModelPrice.model)).all()

    rows = [
        {
            "price": price,
            # A price with no provider applies to all: the label must
            # say so, or the row looks incomplete.
            "provider_name": (
                providers[price.provider_id].name
                if price.provider_id in providers
                else "Tous les fournisseurs"
            ),
            "flat_label": (
                format_cost(price.flat_cost_min, price.flat_cost_max)
                if price.flat_cost_max
                else "—"
            ),
            "input_label": format_amount(price.input_price_per_mtok),
            "output_label": format_amount(price.output_price_per_mtok),
        }
        for price in prices
    ]

    return templates.TemplateResponse(request, "backend/llm/prices.html", {
        "request": request,
        "prices": rows,
        "providers": list(providers.values()),
        "usd_to_eur": get_usd_to_eur(session),
    })


def _parse_amount(value):
    """Converts a money input, tolerating a decimal comma.

    The form is used by French speakers: "0,035" must be
    accepted just like "0.035", otherwise the input fails in a
    way nobody understands. Returns `None` if the value is not a positive number.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        parsed = float(text.replace(",", "."))
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


@backend_router.post("/llm/settings/rate")
def save_rate(request: Request, session: SessionDep, usd_to_eur: str = Form(...)):
    """Stores the dollar → euro conversion rate.

    The rate only applies to future entries: prices already converted
    stay unchanged, so that a cost already recorded does not move
    retroactively.
    """
    if not is_admin(request, session):
        return RedirectResponse(url="/", status_code=403)

    rate = _parse_amount(usd_to_eur)
    if not rate:
        return RedirectResponse(
            url="/backend/llm/prices?error=taux_invalide", status_code=303
        )

    set_setting(
        session,
        USD_TO_EUR_KEY,
        rate,
        description="Taux dollar → euro appliqué aux tarifs saisis en dollars.",
    )
    return RedirectResponse(url="/backend/llm/prices?success=taux_enregistre", status_code=303)


@backend_router.post("/llm/prices/save")
def save_price(
    request: Request,
    session: SessionDep,
    model: str = Form(...),
    flat_cost_min: str = Form("0"),
    flat_cost_max: str = Form("0"),
    input_price_per_mtok: str = Form("0"),
    output_price_per_mtok: str = Form("0"),
    currency: str = Form("EUR"),  # devise de saisie : EUR ou USD
    provider_id: str = Form(""),  # empty = generic price
    note: str = Form(""),
    price_id: str = Form(""),  # empty = creation
):
    """Creates or updates a price, converting to euros if needed.

    A single entry point for both operations: the creation form
    and the edit form differ only by the presence of `price_id`, and the
    validation rules are identical.
    """
    if not is_admin(request, session):
        return RedirectResponse(url="/", status_code=403)

    model = (model or "").strip()
    if not model:
        return RedirectResponse(
            url="/backend/llm/prices?error=modele_requis", status_code=303
        )

    amounts = {
        "flat_min": _parse_amount(flat_cost_min),
        "flat_max": _parse_amount(flat_cost_max),
        "price_in": _parse_amount(input_price_per_mtok),
        "price_out": _parse_amount(output_price_per_mtok),
    }
    if any(value is None for value in amounts.values()):
        return RedirectResponse(
            url="/backend/llm/prices?error=montant_invalide", status_code=303
        )

    # A high bound lower than the low bound would give an inverted
    # range, hence inconsistent totals. An exact flat fee is entered with
    # a single value: the max is then aligned on the min.
    if not amounts["flat_max"]:
        amounts["flat_max"] = amounts["flat_min"]
    if amounts["flat_max"] < amounts["flat_min"]:
        return RedirectResponse(
            url="/backend/llm/prices?error=fourchette_inversee", status_code=303
        )

    # Single conversion at entry: everything stored is in euros.
    conversion_note = ""
    if currency.upper() == "USD":
        rate = get_usd_to_eur(session)
        amounts = {key: value * rate for key, value in amounts.items()}
        conversion_note = f"converti de USD au taux {rate} le {date.today():%d/%m/%Y}"

    provider = int(provider_id) if provider_id.strip() else None
    if provider is not None and not session.get(LLMProvider, provider):
        return RedirectResponse(
            url="/backend/llm/prices?error=fournisseur_introuvable", status_code=303
        )

    if price_id.strip():
        row = session.get(LLMModelPrice, int(price_id))
        if not row:
            return RedirectResponse(
                url="/backend/llm/prices?error=introuvable", status_code=303
            )
    else:
        # Refuse a duplicate: two prices for the same pair would make the
        # cost depend on the reading order, hence not reproducible.
        existing = session.exec(
            select(LLMModelPrice).where(
                LLMModelPrice.model == model,
                LLMModelPrice.provider_id == provider,
            )
        ).first()
        if existing:
            return RedirectResponse(
                url="/backend/llm/prices?error=tarif_deja_defini", status_code=303
            )
        row = LLMModelPrice()

    row.model = model
    row.provider_id = provider
    row.flat_cost_min = amounts["flat_min"]
    row.flat_cost_max = amounts["flat_max"]
    row.input_price_per_mtok = amounts["price_in"]
    row.output_price_per_mtok = amounts["price_out"]

    note = note.strip()
    # The conversion trace is kept: without it, there is no way to know
    # later whether an amount in the database was converted, and at what rate.
    row.note = " — ".join(part for part in (note, conversion_note) if part) or None

    session.add(row)
    session.commit()

    return RedirectResponse(url="/backend/llm/prices?success=enregistre", status_code=303)


@backend_router.post("/llm/prices/{price_id}/delete")
def delete_price(request: Request, price_id: int, session: SessionDep):
    """Deletes a price.

    No lock: unlike a provider, a price is referenced by
    no row. Deleting it simply makes the summaries concerned not
    priceable, which is reversible by recreating it.
    """
    if not is_admin(request, session):
        return RedirectResponse(url="/", status_code=403)

    row = session.get(LLMModelPrice, price_id)
    if row:
        session.delete(row)
        session.commit()

    return RedirectResponse(url="/backend/llm/prices?success=supprime", status_code=303)
