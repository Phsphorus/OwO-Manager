#!/usr/bin/env python3
"""Run safe update-gate simulations in a temporary directory only."""
import argparse
import json
import tempfile
from update_gate_journal import JournalError, REQUIRED
from update_gate_session import GateSession


def run(scenario):
    events = []
    checks = {name: True for name in REQUIRED}
    with tempfile.TemporaryDirectory(prefix='owo-gate-simulation-') as directory:
        with GateSession(directory) as session:
            session.begin('simulation')
            events.append(session.status())
            try:
                if scenario == 'failed-check': checks['storage'] = False
                session.advance('preparing', 'prepared', checks)
                events.append(session.status())
                if scenario != 'interrupted':
                    session.advance('prepared', 'applying')
                    events.append(session.status())
                    if scenario == 'update-failed':
                        session.block('Simulated update failure')
                        events.append(session.status())
                    else:
                        session.advance('applying', 'awaiting_boot')
                        session.advance('awaiting_boot', 'verifying')
                        session.advance('verifying', 'complete', checks)
                        events.append(session.status())
            except JournalError as error:
                events.append({'diagnostic': str(error), 'state': session.status()})
        if scenario == 'interrupted':
            with GateSession(directory) as resumed:
                events.append(resumed.status())
    return {'simulation_only': True, 'scenario': scenario, 'events': events}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario', choices=('success', 'failed-check', 'interrupted', 'update-failed'))
    args = parser.parse_args()
    print(json.dumps(run(args.scenario), indent=2))


if __name__ == '__main__':
    main()
