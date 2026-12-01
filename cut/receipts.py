from dataclasses import dataclass
import json

from fabric.intervals import Span
from pattern.placement import Placement
from workshop_values import canonical_json, conflict, fields


RECEIPT_SCHEMA = '''
CREATE TABLE IF NOT EXISTS receipts (
    cut_id TEXT PRIMARY KEY NOT NULL,
    operation_id TEXT UNIQUE NOT NULL,
    ticket_id TEXT UNIQUE NOT NULL REFERENCES intakes(ticket_id),
    payload TEXT NOT NULL,
    returned INTEGER NOT NULL DEFAULT 0 CHECK (returned IN (0, 1))
);
'''


@dataclass(frozen=True)
class DeviceProof:
    sequence: int
    placement: Placement

    @classmethod
    def read(cls, data):
        if not isinstance(data, dict):
            raise conflict('device_proof must be the blade original evidence')
        fields(data, ('sequence', 'placement'))
        sequence = data['sequence']
        if type(sequence) is not int or sequence <= 0:
            raise conflict('device_proof.sequence must be a positive integer')
        return cls(sequence, Placement.read(data['placement']))

    def to_payload(self):
        return {'sequence': self.sequence, 'placement': self.placement.to_payload()}


@dataclass(frozen=True)
class CutReceipt:
    cut_id: str
    operation_id: str
    ticket_id: str
    intake_id: str
    placement: Placement
    span: Span
    device_proof: DeviceProof | None = None

    @classmethod
    def from_payload(cls, payload):
        proof = payload.get('device_proof')
        return cls(payload['cut_id'], payload['operation_id'], payload['ticket_id'],
                   payload['intake_id'], Placement.read(payload['placement']),
                   Span.read(payload['span']),
                   None if proof is None else DeviceProof.read(proof))

    def to_payload(self):
        payload = {
            'cut_id': self.cut_id, 'operation_id': self.operation_id,
            'ticket_id': self.ticket_id, 'intake_id': self.intake_id,
            'placement': self.placement.to_payload(), 'span': self.span.to_payload(),
        }
        if self.device_proof is not None:
            payload['device_proof'] = self.device_proof.to_payload()
        return payload


@dataclass(frozen=True)
class StoredCut:
    receipt: CutReceipt
    returned: bool


def _stored(row):
    if row is None:
        return None
    return StoredCut(CutReceipt.from_payload(json.loads(row['payload'])), bool(row['returned']))


def find_by_operation(db, operation_id):
    row = db.execute('SELECT payload, returned FROM receipts WHERE operation_id = ?',
                     (operation_id,)).fetchone()
    return _stored(row)


def find_by_ticket(db, ticket_id):
    row = db.execute('SELECT payload, returned FROM receipts WHERE ticket_id = ?',
                     (ticket_id,)).fetchone()
    return _stored(row)


def load_receipt(db, cut_id, *, archived=False):
    schema = 'returned' if archived else 'main'
    row = db.execute(f'SELECT payload, returned FROM {schema}.receipts WHERE cut_id = ?',
                     (cut_id,)).fetchone()
    return _stored(row)


def save_receipt(db, receipt):
    db.execute('INSERT INTO receipts (cut_id, operation_id, ticket_id, payload) VALUES (?, ?, ?, ?)',
               (receipt.cut_id, receipt.operation_id, receipt.ticket_id,
                canonical_json(receipt.to_payload())))
    return receipt


def mark_receipt_returned(db, cut_id):
    changed = db.execute('UPDATE returned.receipts SET returned = 1 WHERE cut_id = ? AND returned = 0',
                         (cut_id,)).rowcount
    if changed != 1:
        raise conflict('The original cut is not awaiting return')
