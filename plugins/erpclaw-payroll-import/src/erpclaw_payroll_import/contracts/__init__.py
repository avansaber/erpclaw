"""The cards and reads of the Payroll import app."""
from .map import CONTRACTS as MAP_CONTRACTS
from .payment import CONTRACTS as PAYMENT_CONTRACTS
from .run import CONTRACTS as RUN_CONTRACTS

CONTRACTS = [*MAP_CONTRACTS, *RUN_CONTRACTS, *PAYMENT_CONTRACTS]
