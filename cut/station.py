import argparse
from contextlib import closing
from functools import partial
from pathlib import Path

from cut.blade_client import BladeClient
from cut.device import DEVICE_SCHEMA, PENDING_STATUS, execute_instrumented_cut
from cut.execute import CutRequest, execute_cut
from cut.intake import INTAKE_SCHEMA, intake_ticket, load_intake
from cut.receipts import RECEIPT_SCHEMA
from cut.spoilage import SPOILAGE_SCHEMA, SpoilageReceipt, register_spoilage
from issue.packets import read_ticket_packet
from workshop_db import connect, initialize
from workshop_http import JsonHandler, reply, serve_local
from workshop_values import missing


def open_station(db_path):
    return initialize(db_path, (INTAKE_SCHEMA, RECEIPT_SCHEMA, SPOILAGE_SCHEMA, DEVICE_SCHEMA))


class StationHandler(JsonHandler):
    def __init__(self, *args, db_path, blade_url=None, channel_policy='drain', **kwargs):
        self.db_path = db_path
        self.blade = None if blade_url is None else BladeClient(blade_url)
        self.channel_policy = channel_policy
        super().__init__(*args, **kwargs)

    def _run_cut(self, db, request):
        intake = load_intake(db, request.ticket_id)
        instrumented = intake is not None and intake.packet.instrumented
        if instrumented:
            outcome = execute_instrumented_cut(db, self.blade, self.channel_policy, request)
            if getattr(outcome, 'status', None) == PENDING_STATUS:
                return reply(202, outcome.to_payload())
            return outcome.to_payload()
        return execute_cut(db, request).to_payload()

    def dispatch(self, method, path, body):
        if method == 'POST':
            with closing(connect(self.db_path)) as db:
                if path == '/intake/cut-tickets':
                    return intake_ticket(db, read_ticket_packet(body)).to_payload()
                if path == '/cuts':
                    return self._run_cut(db, CutRequest.read(body))
                if path == '/spoilages':
                    return register_spoilage(db, SpoilageReceipt.read_request(body)).to_payload()
        raise missing('Unknown station endpoint')


def serve_station(db_path, port=0, blade_port=None, channel_policy='drain'):
    db_path = Path(db_path).resolve()
    with closing(open_station(db_path)):
        pass
    blade_url = None if blade_port is None else f'http://127.0.0.1:{blade_port}'
    handler = partial(StationHandler, db_path=db_path, blade_url=blade_url,
                      channel_policy=channel_policy)
    serve_local(handler, port)


def main():
    parser = argparse.ArgumentParser(description='Run the offline cutting station HTTP service')
    parser.add_argument('--db', required=True)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--blade-port', type=int, default=None,
                        help='Loopback port of the instrumented blade simulator')
    parser.add_argument('--channel-policy', choices=('drain', 'isolate'), default='drain',
                        help='Workshop-wide continuation policy for stale blade channels')
    args = parser.parse_args()
    serve_station(args.db, args.port, args.blade_port, args.channel_policy)


if __name__ == '__main__':
    main()
