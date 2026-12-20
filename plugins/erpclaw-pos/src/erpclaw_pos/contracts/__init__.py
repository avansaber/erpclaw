"""The Point of sale app's till, session and sale tools."""
from .sale import CONTRACTS as SALES, RETURN
from .session import CONTRACTS as SESSIONS
from .till import CONTRACTS as TILLS
from ..receipt import RECEIPT

CONTRACTS = [*TILLS, SESSIONS[0], *SALES, RECEIPT, *SESSIONS[1:], RETURN]
