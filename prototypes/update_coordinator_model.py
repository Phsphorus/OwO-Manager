"""Test-only orchestration of the journal and fake update callbacks.

No real updater, RAUC handler, or operating-system setting may be called by this
model. The callback is deliberately injected only for isolated tests.
"""
from update_gate_journal import JournalError, MESSAGE


class Coordinator:
    def __init__(self, session):
        self.session = session

    def prepare_and_start(self, transaction, checks, fake_stock_handler):
        self.session.begin(transaction)
        # Failure to persist or validate must stop before the side effect.
        self.session.advance('preparing', 'prepared', checks)
        self.session.advance('prepared', 'applying')
        try:
            result = fake_stock_handler()
        except Exception as error:
            # Do not put exception text or callback arguments in persistent logs.
            self.session.block('Simulated stock handler raised ' + type(error).__name__ + '; cleanup verification required')
            raise JournalError(MESSAGE + ' Stock handler failed; verify cleanup.') from error
        if type(result) is not int or result != 0:
            self.session.block('Simulated stock handler failed; cleanup verification required')
            raise JournalError(MESSAGE + ' Stock handler failed; verify cleanup.')
        # A successful pre-install does NOT mean the update succeeded.
        return self.session.status()

    def observe_staging(self, succeeded):
        if succeeded is not True:
            self.session.block('Simulated update failed or its result is unknown; cleanup verification required')
            raise JournalError(MESSAGE + ' Update failed or result unknown; verify cleanup.')
        return self.session.advance('applying', 'awaiting_boot')
