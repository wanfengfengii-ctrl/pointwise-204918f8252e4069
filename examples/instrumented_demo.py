"""Demonstrate an instrumented trial through a lost blade reply.

The workshop-wide continuation policy is drain (the default): stale blade
channels are closed, already-queued instructions keep their strike
eligibility, and the station never re-issues an instruction until it has
verified that no earlier instruction can still strike. Run with:

    python3 -B -m examples.instrumented_demo
"""
import json

from tests.support import Workshop


def must(actual, expected, context):
    if actual != expected:
        raise AssertionError(f'{context}: expected {expected!r}, got {actual!r}')


def main():
    with Workshop() as workshop:
        workshop.start('blade')
        blade_port = workshop.ports['blade']
        workshop.stop('station')
        workshop.start('station', blade_port=blade_port, channel_policy='drain')

        def call(side, method, path, body=None):
            status, data = workshop.request(side, method, path, body)
            if status >= 400:
                raise AssertionError(f'{path} failed with {status}: {data}')
            return status, data

        call('desk', 'POST', '/rolls', {
            'roll_id': 'ROLL-TRIAL', 'width': 4, 'length': 16, 'grain': 'along',
            'stripe_period': 4, 'flaws': [[0, 2]],
        })
        call('desk', 'POST', '/patterns', {
            'pattern_id': 'FRONT-M', 'piece': 'front', 'size': 'M', 'width': 1,
            'length': 2, 'grain': 'along', 'stripe_offset': 2,
        })
        _, first = call('desk', 'POST', '/cut-tickets', {
            'ticket_id': 'FIRST', 'roll_id': 'ROLL-TRIAL', 'pattern_id': 'FRONT-M',
            'placement': {'x': 0, 'y': 2, 'width': 1, 'length': 2, 'grain': 'along'},
            'instrumented': True,
        })
        print(json.dumps({'issued_ticket': first}, sort_keys=True))

        call('station', 'POST', '/intake/cut-tickets', first)
        request = {'operation_id': 'C1', 'ticket_id': 'FIRST', 'placement': first['placement']}

        # Arm the blade so the first attempt strikes, then withholds the reply.
        call('blade', 'POST', '/fixture/arm', {'mode': 'drop_after'})
        pending_status, pending = workshop.request('station', 'POST', '/cuts', request)
        must(pending_status, 202, 'lost strike reply')
        must(pending, {'operation_id': 'C1', 'status': 'pending'}, 'pending body')
        print(json.dumps({'lost_reply': {'status': pending_status, 'body': pending}}, sort_keys=True))

        # The real cut is already durable on the blade; the reply was not.
        _, state = workshop.request('blade', 'GET', '/state')
        must(state['sequence'], 8, 'blade sequence after the hidden strike')
        call('blade', 'POST', '/fixture/release-reply', {})

        # Reopen the station and continue with the same operation and parameters.
        workshop.restart('station', blade_port=blade_port, channel_policy='drain')
        _, receipt = call('station', 'POST', '/cuts', request)
        must(receipt['device_proof'],
             {'sequence': 8, 'placement': first['placement']}, 'recovered evidence')
        print(json.dumps({'recovered_first_receipt': receipt}, sort_keys=True))

        # A second trial can only run after the first evidence is secured.
        _, second = call('desk', 'POST', '/cut-tickets', {
            'ticket_id': 'SECOND', 'roll_id': 'ROLL-TRIAL', 'pattern_id': 'FRONT-M',
            'placement': {'x': 3, 'y': 6, 'width': 1, 'length': 2, 'grain': 'along'},
            'instrumented': True,
        })
        call('station', 'POST', '/intake/cut-tickets', second)
        _, second_receipt = call('station', 'POST', '/cuts', {
            'operation_id': 'C2', 'ticket_id': 'SECOND', 'placement': second['placement'],
        })
        must(second_receipt['device_proof']['sequence'], 9, 'second cut sequence')

        # The desk checks the trial marker, the station archive and the evidence.
        _, handover = call('desk', 'POST', '/settlements', {
            'ticket_id': 'FIRST', 'cut_receipt': receipt, 'disposition': 'good',
        })
        must(handover['cut_receipt']['device_proof'], receipt['device_proof'],
             'sealed handover evidence')
        _, fetched = call('desk', 'GET', '/handovers/FIRST')
        must(fetched, handover, 'handover retrieval')
        print(json.dumps({'sealed_handover': {
            'handover_id': handover['handover_id'], 'piece_id': handover['piece_id'],
            'shift': handover['shift'], 'device_proof': handover['cut_receipt']['device_proof'],
            'actual_use': handover['actual_use'],
        }}, sort_keys=True))


if __name__ == '__main__':
    main()
