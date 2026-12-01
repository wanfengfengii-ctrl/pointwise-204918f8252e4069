from dataclasses import dataclass
import json

from cut.blade_client import BladeUnavailable, ChannelRejected
from cut.intake import load_intake
from cut.receipts import CutReceipt, DeviceProof, find_by_operation, find_by_ticket, save_receipt
from pattern.placement import Placement
from workshop_db import write_transaction
from workshop_values import canonical_json, conflict


DEVICE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS device_operations (
    operation_id TEXT PRIMARY KEY NOT NULL,
    ticket_id TEXT UNIQUE NOT NULL REFERENCES intakes(ticket_id),
    channel TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    baseline_sequence INTEGER NOT NULL,
    payload TEXT NOT NULL
);
'''


PENDING_STATUS = 'pending'


@dataclass(frozen=True)
class PendingCut:
    operation_id: str
    status: str = PENDING_STATUS

    def to_payload(self):
        return {'operation_id': self.operation_id, 'status': self.status}


def pending_reply(operation_id):
    return PendingCut(operation_id)


@dataclass(frozen=True)
class DeviceOperation:
    operation_id: str
    ticket_id: str
    channel: str
    attempt: int
    baseline_sequence: int

    def to_payload(self):
        return {
            'operation_id': self.operation_id, 'ticket_id': self.ticket_id,
            'channel': self.channel, 'attempt': self.attempt,
            'baseline_sequence': self.baseline_sequence,
        }


def find_device_operation(db, operation_id):
    row = db.execute(
        'SELECT operation_id, ticket_id, channel, attempt, baseline_sequence, payload '
        'FROM device_operations WHERE operation_id = ?', (operation_id,)).fetchone()
    if row is None:
        return None
    data = json.loads(row['payload'])
    return DeviceOperation(data['operation_id'], data['ticket_id'], data['channel'],
                           data['attempt'], data['baseline_sequence'])


def _save_operation(db, operation):
    db.execute(
        'INSERT INTO device_operations (operation_id, ticket_id, channel, attempt, '
        'baseline_sequence, payload) VALUES (?, ?, ?, ?, ?, ?)',
        (operation.operation_id, operation.ticket_id, operation.channel, operation.attempt,
         operation.baseline_sequence, canonical_json(operation.to_payload())))


def _update_operation(db, operation):
    db.execute('UPDATE device_operations SET channel = ?, attempt = ?, baseline_sequence = ?, payload = ? '
               'WHERE operation_id = ?',
               (operation.channel, operation.attempt, operation.baseline_sequence,
                canonical_json(operation.to_payload()), operation.operation_id))


def _next_channel(db, operation_id, attempt):
    # Channel identifiers are workshop identifiers (1..120 chars). Every retry
    # gets a fresh channel derived from the attempt number, so the station
    # never reuses a path the blade may still hold.
    suffix = f'-A{attempt}'
    stem = operation_id[:120 - len(suffix)]
    channel = stem + suffix
    existing = db.execute('SELECT 1 FROM device_operations WHERE channel = ?', (channel,)).fetchone()
    if existing is not None:
        raise conflict('The blade channel for this attempt is already in use')
    return channel


def _validate_pending_request(db, request):
    intake = load_intake(db, request.ticket_id)
    if intake is None:
        raise conflict('The frozen ticket has not been received')
    if not intake.packet.instrumented:
        raise conflict('This ticket was not issued as an instrumented trial')
    if request.placement != intake.packet.placement:
        raise conflict('The actual placement differs from the complete frozen placement')
    other = find_by_ticket(db, request.ticket_id)
    if other is not None and other.receipt.operation_id != request.operation_id:
        raise conflict('This ticket has already been cut under another operation')
    return intake


def _other_pending_operation(db, operation_id):
    row = db.execute(
        'SELECT operation_id FROM device_operations WHERE operation_id != ? LIMIT 1',
        (operation_id,)).fetchone()
    if row is not None:
        raise conflict('Another instrumented cut is still awaiting blade confirmation')


def _finalize(db, operation, state, intake):
    last_cut = state.get('last_cut')
    sequence = state.get('sequence')
    if (not isinstance(last_cut, dict) or last_cut.get('sequence') != sequence
            or type(sequence) is not int or sequence <= operation.baseline_sequence):
        return None
    actual = Placement.read(last_cut['placement'])
    if actual != intake.packet.placement:
        raise conflict('The blade struck a different placement than the frozen trial')
    proof = DeviceProof(sequence, actual)
    receipt = CutReceipt(operation.operation_id, operation.operation_id,
                         operation.ticket_id, intake.intake_id, actual, actual.span, proof)
    saved = save_receipt(db, receipt)
    db.execute('DELETE FROM device_operations WHERE operation_id = ?', (operation.operation_id,))
    return saved


def execute_instrumented_cut(db, blade, channel_policy, request):
    """Drive one instrumented cut through its pending/confirmed lifecycle.

    Returns a 200 CutReceipt once real blade evidence is persisted, otherwise
    a 202 PendingCut while an old instruction may still strike.
    """
    if blade is None:
        raise conflict('This station is not configured with an instrumented blade')
    with write_transaction(db):
        prior = find_by_operation(db, request.operation_id)
        if prior is not None:
            receipt = prior.receipt
            if (receipt.ticket_id, receipt.placement) != (request.ticket_id, request.placement):
                raise conflict('operation_id already identifies a different cut request')
            if receipt.device_proof is None:
                raise conflict('operation_id already identifies a non-instrumented cut')
            return receipt
        operation = find_device_operation(db, request.operation_id)
        if operation is not None:
            if operation.ticket_id != request.ticket_id:
                raise conflict('operation_id already identifies a different cut request')
            intake = _validate_pending_request(db, request)
            if request.placement != intake.packet.placement:
                raise conflict('operation_id already identifies a different cut request')
        else:
            intake = _validate_pending_request(db, request)
            _other_pending_operation(db, request.operation_id)
            operation = None
        # Reconcile an in-flight operation before issuing any new instruction.
        if operation is not None:
            try:
                state = blade.read_state()
            except BladeUnavailable:
                return pending_reply(operation.operation_id)
            confirmed = _finalize(db, operation, state, intake)
            if confirmed is not None:
                return confirmed
            closure = blade.close_channel(operation.channel, channel_policy)
            if channel_policy == 'drain' and not closure.get('quiescent'):
                # A queued old instruction still owns the next strike.
                return pending_reply(operation.operation_id)
            state = blade.read_state()
            confirmed = _finalize(db, operation, state, intake)
            if confirmed is not None:
                return confirmed
            # Verified: the old instruction cannot strike any more and never did.
            baseline = state['sequence']
            next_attempt = operation.attempt + 1
            channel = _next_channel(db, request.operation_id, next_attempt)
            operation = DeviceOperation(request.operation_id, request.ticket_id, channel,
                                        next_attempt, baseline)
            _update_operation(db, operation)
        else:
            try:
                state = blade.read_state()
            except BladeUnavailable:
                # No pending row is needed: nothing was ever sent to the blade,
                # so the same request can be retried as a fresh first attempt.
                return pending_reply(request.operation_id)
            channel = _next_channel(db, request.operation_id, 1)
            operation = DeviceOperation(request.operation_id, request.ticket_id, channel, 1,
                                        state['sequence'])
            _save_operation(db, operation)
        pending = operation
        placement_payload = intake.packet.placement.to_payload()

    # The blade call stays outside the SQLite transaction: a hung reply must
    # never hold the database lock, and the pending row is already durable.
    try:
        blade.strike(pending.channel, placement_payload)
    except ChannelRejected as exc:
        raise conflict(str(exc)) from exc
    except BladeUnavailable:
        return pending_reply(pending.operation_id)

    with write_transaction(db):
        operation = find_device_operation(db, request.operation_id)
        if operation is None:
            confirmed = find_by_operation(db, request.operation_id)
            if confirmed is None:
                raise conflict('The instrumented operation disappeared before confirmation')
            return confirmed.receipt
        intake = _validate_pending_request(db, request)
        state = blade.read_state()
        confirmed = _finalize(db, operation, state, intake)
        if confirmed is None:
            return pending_reply(operation.operation_id)
        return confirmed
