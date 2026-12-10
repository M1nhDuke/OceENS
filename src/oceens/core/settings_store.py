"""Reading and writing application settings (`settings` table).

Today there is a single setting: the dollar → euro exchange rate. LLM
providers publish in dollars, the application counts in euros, and the rate
can neither be hard-coded (it moves) nor fetched automatically (we do not want
an outgoing network call at startup, and a daily rate would make
amounts non-reproducible from one view to the next).

The rate is only used at **entry**: a price entered in dollars is converted once
and then stored in euros. Changing the rate later therefore does not rewrite
existing prices — which is intended: a price already applied to past
summaries must not change retroactively.
"""

import logging

from oceens.models import Setting

logger = logging.getLogger("uvicorn.error")

USD_TO_EUR_KEY = "usd_to_eur_rate"

# Starting value, to be checked and adjusted in the admin. It is not
# an "official" rate: it is an explicit starting point, better than an
# invisible hard-coded rate or a conversion silently left out.
DEFAULT_USD_TO_EUR = 0.92


def get_setting(session, key, default=None):
    """Returns a setting's text value, or `default` if it is absent."""
    row = session.get(Setting, key)
    return row.value if row and row.value is not None else default


def set_setting(session, key, value, description=None):
    """Creates or updates a setting."""
    row = session.get(Setting, key)
    if row is None:
        row = Setting(key=key, description=description)
    row.value = str(value)
    if description:
        row.description = description
    session.add(row)
    session.commit()
    return row


def get_usd_to_eur(session):
    """Dollar → euro conversion rate, falling back to the default value.

    An unreadable setting (corrupted entry, empty value) must not prevent
    costs from being displayed: we log it and fall back to the default
    value rather than propagating an exception up to the page.
    """
    raw = get_setting(session, USD_TO_EUR_KEY)
    if raw is None:
        return DEFAULT_USD_TO_EUR

    try:
        rate = float(str(raw).replace(",", "."))
    except ValueError:
        logger.warning(
            "Taux %s illisible (%r) : repli sur %s", USD_TO_EUR_KEY, raw, DEFAULT_USD_TO_EUR
        )
        return DEFAULT_USD_TO_EUR

    if rate <= 0:
        logger.warning("Taux %s invalide (%s) : repli sur %s", USD_TO_EUR_KEY, rate,
                       DEFAULT_USD_TO_EUR)
        return DEFAULT_USD_TO_EUR

    return rate
