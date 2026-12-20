"""Cards and reads of the Fixed assets app."""
from . import asset, category, depreciation, disposal

CONTRACTS = [*category.CONTRACTS, *asset.CONTRACTS, *depreciation.CONTRACTS, *disposal.CONTRACTS]
