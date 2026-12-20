"""The cards and reads of the Ledger file link app."""
from .batch import CONTRACTS as BATCH_CONTRACTS
from .map import CONTRACTS as MAP_CONTRACTS

CONTRACTS = [*MAP_CONTRACTS, *BATCH_CONTRACTS]
