"""Simulate a RAUC pre-install chain; never install or run this as a handler.

This is a pure model: supplied functions represent the gate and existing
SteamOS handler. It performs no config changes, authorization, or subprocesses.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Outcome:
    allowed: bool
    reason: str
    stock_called: bool = False
    stock_cleanup_verification_required: bool = False


def evaluate(gate, stock):
    """Deny on gate/stock failure; invoke stock once, only after gate passes."""
    try:
        result = gate()
    except Exception:
        return Outcome(False, 'Gate failed; update denied')
    if result is not True:
        return Outcome(False, 'Gate did not authorize; update denied')
    try:
        code = stock()
    except Exception:
        return Outcome(False, 'Original pre-install handler failed; update denied; verify cleanup',True,True)
    if type(code) is not int or code != 0:
        return Outcome(False, 'Original pre-install handler returned failure; update denied; verify cleanup',True,True)
    return Outcome(True, 'Model checks passed; not authorization for a real update',True,True)
