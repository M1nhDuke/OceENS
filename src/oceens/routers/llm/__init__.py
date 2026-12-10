"""LLM administration: providers, prices and costs.

Grouped into a package because the LLM part is now three distinct
screens (providers, price list, costs) that share the same
access control and the same models.

The public URLs stay unchanged (`/backend/providers`, …): this
grouping tidies the code, it does not move the pages. Existing links, bookmarks and
redirects therefore keep working.
"""

from oceens.routers.llm import costs, prices, providers

__all__ = ["costs", "prices", "providers"]
