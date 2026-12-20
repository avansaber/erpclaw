"""The cards and reads of the Projects app."""
from .project import CONTRACTS as PROJECT_CONTRACTS
from .billing import CONTRACTS as BILLING_CONTRACTS
from .task import ADD_TASK
from .time import CONTRACTS as TIME_CONTRACTS

CONTRACTS = [*PROJECT_CONTRACTS, ADD_TASK, *TIME_CONTRACTS, *BILLING_CONTRACTS]
