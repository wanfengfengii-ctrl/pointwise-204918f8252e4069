from contextlib import closing
from copy import deepcopy

from cut.station import open_station
from tests.support import WorkshopCase, scenario
from workshop_db import connect


FIRST_PLACEMENT = {'x': 0, 'y': 2, 'width': 1, 'length': 2, 'grain': 'along'}
SECOND_PLACEMENT = {'x': 3, 'y': 6, 'width': 1, 'length': 2, 'grain': 'along'}


class InstrumentedCase(WorkshopCase):
    channel_policy = 'drain'

    def setUp(self):
        super().setUp()
        self.workshop.start('blade')
        blade_port = self.workshop.ports['blade']
        self.workshop.stop('station')
        self.workshop.start('station', blade_port=blade_port, channel_policy=self.channel_policy)
        self.roll('ROLL-SAT', width=4, stripe_period=4, flaws=[[0, 2]])
        self.pattern('FRONT-M', stripe_offset=2)

    def blade(self, path, body):
        status, data = self.workshop.request('blade', 'POST', path, body)
        self.assertEqual(status, 200, data)
        return data

    def blade_state(self):
        status, data = self.workshop.request('blade', 'GET', '/state')
        self.assertEqual(status, 200)
        return data

    def trial_ticket(self, ticket_id, placement):
        return self.post('desk', '/cut-tickets', {
            'ticket_id': ticket_id, 'roll_id': 'ROLL-SAT', 'pattern_id': 'FRONT-M',
            'placement': placement, 'instrumented': True,
        })

    def trial(self, ticket, operation_id):
        self.post('station', '/intake/cut-tickets', ticket)
        return self.post('station', '/cuts',
                         {'operation_id': operation_id, 'ticket_id': ticket['ticket_id'],
                          'placement': ticket['placement']})

    def trial_pending(self, ticket, operation_id):
        self.post('station', '/intake/cut-tickets', ticket)
        return self.post('station', '/cuts',
                         {'operation_id': operation_id, 'ticket_id': ticket['ticket_id'],
                          'placement': ticket['placement']}, status=202)

    def device_rows(self):
        with closing(connect(self.workshop.db_path('station'))) as db:
            return db.execute('SELECT operation_id, channel, attempt, baseline_sequence '
                              'FROM device_operations').fetchall()


class DrainPolicyTests(InstrumentedCase):
    channel_policy = 'drain'

    def test_queued_loss_drains_old_instruction(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        self.blade('/fixture/arm', {'mode': 'queue'})
        pending = self.trial_pending(first, 'C1')
        self.assertEqual(pending, {'operation_id': 'C1', 'status': 'pending'})
        self.assertEqual(self.blade_state(), {'sequence': 7, 'last_cut': None})
        # While the queued old instruction may still strike, retrying stays pending.
        again = self.post('station', '/cuts',
                          {'operation_id': 'C1', 'ticket_id': 'FIRST', 'placement': FIRST_PLACEMENT},
                          status=202)
        self.assertEqual(again, pending)
        # Drain the channel: the queued instruction becomes real cut #8.
        advanced = self.blade('/fixture/advance', {})
        self.assertEqual(advanced, {'cut': {'sequence': 8, 'placement': FIRST_PLACEMENT}})
        receipt = self.post('station', '/cuts',
                            {'operation_id': 'C1', 'ticket_id': 'FIRST', 'placement': FIRST_PLACEMENT})
        self.assertEqual(receipt['cut_id'], 'C1')
        self.assertEqual(receipt['device_proof'], {'sequence': 8, 'placement': FIRST_PLACEMENT})
        self.assertEqual(self.device_rows(), [])
        scenario('blade.drain.queued', {'operation': 'C1', 'mode': 'queue'},
                 {'sequence': 8, 'status': 'confirmed'},
                 {'sequence': receipt['device_proof']['sequence'], 'status': 'confirmed'},
                 {'pending_rows': 0}, {'pending_rows': len(self.device_rows())},
                 ['cut/device.py', 'cut/blade_client.py', 'cut/blade_sim.py'],
                 'A queued stale instruction keeps its strike eligibility until drained.')

    def test_drop_before_retries_into_unique_cut(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        self.blade('/fixture/arm', {'mode': 'drop_before'})
        pending = self.trial_pending(first, 'C1')
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(self.blade_state()['sequence'], 7)
        # The old channel never entered a queue; reconciliation verifies no
        # strike and re-issues on a fresh channel, producing one real cut.
        receipt = self.trial(first, 'C1')
        self.assertEqual(receipt['device_proof'], {'sequence': 8, 'placement': FIRST_PLACEMENT})
        self.assertEqual(self.blade_state()['sequence'], 8)
        self.post('station', '/cuts',
                  {'operation_id': 'C1', 'ticket_id': 'FIRST', 'placement': FIRST_PLACEMENT})
        self.assertEqual(self.blade_state()['sequence'], 8)

    def test_drop_after_reconciles_persisted_strike(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        self.blade('/fixture/arm', {'mode': 'drop_after'})
        pending = self.trial_pending(first, 'C1')
        self.assertEqual(pending, {'operation_id': 'C1', 'status': 'pending'})
        state = self.blade_state()
        self.assertEqual(state['sequence'], 8)
        self.blade('/fixture/release-reply', {})
        receipt = self.trial(first, 'C1')
        self.assertEqual(receipt['device_proof']['sequence'], 8)
        self.assertEqual(self.blade_state()['sequence'], 8)


class IsolatePolicyTests(InstrumentedCase):
    channel_policy = 'isolate'

    def test_queued_loss_isolates_then_resends(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        self.blade('/fixture/arm', {'mode': 'queue'})
        self.trial_pending(first, 'C1')
        # Under isolate the retry closes the channel, disqualifies the queued
        # instruction and re-issues the same operation as real cut #8.
        receipt = self.trial(first, 'C1')
        self.assertEqual(receipt['device_proof'], {'sequence': 8, 'placement': FIRST_PLACEMENT})
        # Releasing the disqualified queue must produce no further strike.
        self.assertEqual(self.blade('/fixture/advance', {}), {'cut': None})
        self.assertEqual(self.blade_state()['sequence'], 8)
        self.assertEqual(self.device_rows(), [])

    def test_isolate_keeps_cut_that_landed_before_closing(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        self.blade('/fixture/arm', {'mode': 'drop_after'})
        self.trial_pending(first, 'C1')
        self.blade('/fixture/release-reply', {})
        receipt = self.trial(first, 'C1')
        self.assertEqual(receipt['device_proof']['sequence'], 8)
        self.assertEqual(self.blade_state()['sequence'], 8)


class StationRestartTests(InstrumentedCase):
    channel_policy = 'drain'

    def test_pending_survives_station_restart_and_blocks_other_trial(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        second = self.trial_ticket('SECOND', SECOND_PLACEMENT)
        self.post('station', '/intake/cut-tickets', first)
        self.post('station', '/intake/cut-tickets', second)
        self.blade('/fixture/arm', {'mode': 'drop_after'})
        pending = self.post('station', '/cuts',
                            {'operation_id': 'C1', 'ticket_id': 'FIRST', 'placement': FIRST_PLACEMENT},
                            status=202)
        self.assertEqual(pending['status'], 'pending')
        # C2 must not advance the device while C1's evidence is not secured.
        blocked = self.post('station', '/cuts',
                            {'operation_id': 'C2', 'ticket_id': 'SECOND', 'placement': SECOND_PLACEMENT},
                            status=409)
        self.assertIn('awaiting blade confirmation', blocked['message'])
        blade_port = self.workshop.ports['blade']
        self.workshop.restart('station', blade_port=blade_port, channel_policy='drain')
        # Pending row is durable; C2 is still blocked after reopening.
        self.post('station', '/cuts',
                  {'operation_id': 'C2', 'ticket_id': 'SECOND', 'placement': SECOND_PLACEMENT},
                  status=409)
        with closing(open_station(self.workshop.db_path('station'))) as db:
            rows = db.execute('SELECT operation_id, attempt FROM device_operations').fetchall()
            self.assertEqual([tuple(row) for row in rows], [('C1', 1)])
        self.blade('/fixture/release-reply', {})
        c1 = self.post('station', '/cuts',
                       {'operation_id': 'C1', 'ticket_id': 'FIRST', 'placement': FIRST_PLACEMENT})
        self.assertEqual(c1['device_proof']['sequence'], 8)
        # Only now can C2 run; it becomes cut #9 and never overwrote cut #8.
        c2 = self.post('station', '/cuts',
                       {'operation_id': 'C2', 'ticket_id': 'SECOND', 'placement': SECOND_PLACEMENT})
        self.assertEqual(c2['device_proof']['sequence'], 9)
        self.assertEqual(self.blade_state()['last_cut'],
                         {'sequence': 9, 'placement': SECOND_PLACEMENT})
        handover = self.settlement(first, c1)
        self.assertEqual(handover['cut_receipt']['device_proof']['sequence'], 8)
        self.assertEqual(self.get('/handovers/FIRST')['cut_receipt'], c1)
        scenario('blade.restart.pending', {'pending': 'C1', 'next': 'C2'},
                 {'c1': 8, 'c2': 9}, {'c1': c1['device_proof']['sequence'],
                                      'c2': c2['device_proof']['sequence']},
                 {'last_cut': 9}, {'last_cut': self.blade_state()['last_cut']['sequence']},
                 ['cut/device.py', 'cut/station.py', 'accept/evidence.py'],
                 'A pending trial is durable and exclusive until its real cut is finalized.')


class InstrumentedSettlementTests(InstrumentedCase):
    channel_policy = 'drain'

    def test_evidence_conflicts(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        second = self.trial_ticket('SECOND', SECOND_PLACEMENT)
        c1 = self.trial(first, 'C1')
        c2 = self.trial(second, 'C2')
        # Removed device evidence.
        stripped = {key: value for key, value in c1.items() if key != 'device_proof'}
        self.settlement(first, stripped, status=409)
        # Cross-ticket first receipt.
        self.settlement(first, c2, status=409)
        self.get('/handovers/FIRST', 404)
        handover = self.settlement(first, c1)
        self.assertEqual(handover['piece_id'], 'FIRST')
        self.assertEqual(handover['cut_receipt'], c1)

    def test_altered_evidence_rejected(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        receipt = self.trial(first, 'C1')
        tampered = deepcopy(receipt)
        tampered['device_proof']['sequence'] = 99
        self.settlement(first, tampered, status=409)
        self.settlement(first, receipt)

    def test_accepted_operation_param_change_conflicts(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        self.trial(first, 'C1')
        changed = {'operation_id': 'C1', 'ticket_id': 'FIRST',
                   'placement': {**FIRST_PLACEMENT, 'x': 1}}
        self.post('station', '/cuts', changed, status=409)
        self.assertEqual(self.blade_state()['sequence'], 8)

    def test_normal_ticket_rejects_blade_evidence(self):
        ticket = self.ticket('NORMAL', y=10)
        receipt = self.cut(ticket, 'CN')
        self.assertNotIn('device_proof', receipt)
        with_evidence = deepcopy(receipt)
        with_evidence['device_proof'] = {'sequence': 8, 'placement': ticket['placement']}
        self.settlement(ticket, with_evidence, status=409)
        self.settlement(ticket, receipt)

    def test_spoiled_instrumented_cut_keeps_evidence(self):
        first = self.trial_ticket('FIRST', FIRST_PLACEMENT)
        receipt = self.trial(first, 'C1')
        spoiled = self.spoil(receipt)
        handover = self.settlement(first, receipt, 'spoiled', spoiled)
        self.assertEqual(handover['piece_id'], None)
        self.assertEqual(handover['cut_receipt']['device_proof'], receipt['device_proof'])
        self.assertEqual(handover['spoilage_receipt'], spoiled)
