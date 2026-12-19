"""Pure update-gate model for testing only. Does not control system updates."""
from dataclasses import dataclass
from enum import Enum


class Phase(str, Enum):
    IDLE = 'idle'
    PREPARING = 'preparing'
    PREPARED = 'prepared'
    APPLYING = 'applying'
    AWAITING_BOOT = 'awaiting_boot'
    VERIFYING = 'verifying'
    BLOCKED = 'blocked'


class GateError(RuntimeError):
    pass


REQUIRED = frozenset({'account', 'storage', 'recovery', 'update_path', 'quiescence'})


@dataclass(frozen=True)
class Gate:
    phase: Phase = Phase.IDLE
    transaction: str = ''
    error: str = ''

    def start(self, transaction):
        if self.phase != Phase.IDLE or not isinstance(transaction, str) or not transaction.strip():
            raise GateError('Gate is not idle or transaction is invalid')
        return Gate(Phase.PREPARING, transaction)

    def preparation_result(self, checks):
        if self.phase != Phase.PREPARING:
            raise GateError('No preparation in progress')
        if not isinstance(checks, dict):
            return self.fail('Invalid preparation result')
        missing = sorted(k for k in REQUIRED if checks.get(k) is not True)
        if missing:
            return self.fail('Preparation failed or missing: ' + ', '.join(missing))
        return Gate(Phase.PREPARED, self.transaction)

    def applying(self):
        if self.phase != Phase.PREPARED:
            raise GateError('Update denied: preparation is incomplete')
        return Gate(Phase.APPLYING, self.transaction)

    def staged(self):
        if self.phase != Phase.APPLYING:
            raise GateError('Update is not being applied')
        return Gate(Phase.AWAITING_BOOT, self.transaction)

    def booted(self):
        if self.phase != Phase.AWAITING_BOOT:
            raise GateError('No staged update awaiting verification')
        return Gate(Phase.VERIFYING, self.transaction)

    def verified(self, checks):
        if self.phase != Phase.VERIFYING:
            raise GateError('Update is not awaiting verification')
        if not isinstance(checks, dict) or any(checks.get(k) is not True for k in REQUIRED):
            return self.fail('Post-boot verification failed or incomplete')
        return Gate()

    def fail(self, reason):
        if self.phase == Phase.IDLE:
            raise GateError('No update transaction to fail')
        return Gate(Phase.BLOCKED, self.transaction, str(reason) or 'Unknown failure')

    def interrupted(self):
        if self.phase == Phase.IDLE or self.phase == Phase.BLOCKED:
            return self
        return self.fail('Interrupted transaction; manual diagnosis required')

    @property
    def message(self):
        if self.phase == Phase.BLOCKED:
            return 'Update denied: not safe to update now. Diagnose the error before proceeding: ' + self.error
        return self.phase.value
