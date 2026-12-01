from dataclasses import dataclass

from fabric.intervals import Span
from pattern.catalog import FrozenPattern
from pattern.placement import Placement
from pattern.sizing import oriented_extent
from workshop_values import MAX_GRID, canonical_json, fields, grid, identifier, invalid


@dataclass(frozen=True)
class FrozenTicket:
    ticket_id: str
    hold_id: str
    roll_id: str
    pattern: FrozenPattern
    placement: Placement
    span: Span
    phase: int
    instrumented: bool = False

    def to_payload(self):
        payload = {
            'version': 1, 'ticket_id': self.ticket_id, 'hold_id': self.hold_id,
            'roll_id': self.roll_id, 'pattern': self.pattern.to_payload(),
            'placement': self.placement.to_payload(), 'span': self.span.to_payload(),
            'phase': self.phase,
        }
        if self.instrumented:
            payload['instrumented'] = True
        return payload


def freeze_ticket(ticket_id, hold_id, qualified, instrumented=False):
    return FrozenTicket(ticket_id, hold_id, qualified.roll.roll_id, qualified.pattern,
                        qualified.placement, qualified.span, qualified.phase, instrumented)


def read_ticket_packet(data):
    fields(data, ('version', 'ticket_id', 'hold_id', 'roll_id', 'pattern', 'placement', 'span', 'phase'),
           ('instrumented',))
    if type(data['version']) is not int or data['version'] != 1:
        raise invalid('Unsupported ticket version')
    ticket_id = identifier(data['ticket_id'], 'ticket_id')
    hold_id = identifier(data['hold_id'], 'hold_id')
    roll_id = identifier(data['roll_id'], 'roll_id')
    pattern = FrozenPattern.read(data['pattern'])
    placement = Placement.read(data['placement'])
    span = Span.read(data['span'])
    phase = grid(data['phase'], 'phase')
    instrumented = data.get('instrumented', False)
    if type(instrumented) is not bool:
        raise invalid('instrumented must be a boolean')
    if hold_id != ticket_id or phase != pattern.stripe_offset:
        raise invalid('The packet hold or phase is inconsistent')
    if (placement.x < 0 or placement.x + placement.width > MAX_GRID
            or placement.y != span.start or placement.y + placement.length != span.stop
            or placement.grain != pattern.size.grain
            or placement.extent != oriented_extent(pattern.size)):
        raise invalid('The packet placement is inconsistent with its frozen facts')
    return FrozenTicket(ticket_id, hold_id, roll_id, pattern, placement, span, phase, instrumented)


def canonical_ticket(ticket):
    return canonical_json(ticket.to_payload())
