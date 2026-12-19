"""Test-only post-update boot decision model. This performs no system action.

All inputs must eventually come from independently verified platform sources;
this model neither gathers evidence nor persists it.
"""
from dataclasses import dataclass
from enum import Enum
import re


class Decision(str, Enum):
    WAIT = 'wait_for_reboot'
    BLOCK = 'blocked'
    VERIFY = 'verify_post_boot'


@dataclass(frozen=True)
class Result:
    decision: Decision
    reason: str


def valid_token(value):
    return isinstance(value,str) and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}',value))


def valid_boot_id(value):
    return isinstance(value,str) and bool(re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',value))


def decide(plan, observed):
    """Fail closed on missing, contradictory, stale or unconfirmed evidence."""
    required_plan={'transaction','origin_boot_id','origin_slot','target_slot','target_build'}
    required_observed={'transaction','boot_id','slot','build','staging_succeeded','journal_consistent'}
    if not isinstance(plan,dict) or set(plan)!=required_plan or not isinstance(observed,dict) or set(observed)!=required_observed:
        return Result(Decision.BLOCK,'Incomplete or unknown evidence schema')
    if (not valid_token(plan['transaction']) or not valid_boot_id(plan['origin_boot_id']) or
            plan['origin_slot'] not in ('A','B') or plan['target_slot'] not in ('A','B') or
            plan['origin_slot']==plan['target_slot'] or not valid_token(plan['target_build'])):
        return Result(Decision.BLOCK,'Invalid transaction plan')
    if (not valid_token(observed['transaction']) or not valid_boot_id(observed['boot_id']) or
            observed['slot'] not in ('A','B') or not valid_token(observed['build'])):
        return Result(Decision.BLOCK,'Invalid observed boot evidence')
    if observed['transaction']!=plan['transaction']:
        return Result(Decision.BLOCK,'Transaction identity mismatch')
    if observed['staging_succeeded'] is not True or observed['journal_consistent'] is not True:
        return Result(Decision.BLOCK,'Staging or journal consistency unverified')
    if observed['boot_id']==plan['origin_boot_id']:
        if observed['slot']!=plan['origin_slot']:
            return Result(Decision.BLOCK,'Slot changed without a new boot')
        return Result(Decision.WAIT,'No reboot observed; updates remain blocked')
    if observed['slot']!=plan['target_slot']:
        return Result(Decision.BLOCK,'Unexpected boot slot or rollback')
    if observed['build']!=plan['target_build']:
        return Result(Decision.BLOCK,'Booted build differs from staged build')
    return Result(Decision.VERIFY,'Target boot observed; post-boot checks still required')
