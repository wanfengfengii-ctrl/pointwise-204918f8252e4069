import argparse
from contextlib import closing
from functools import partial
import json
from threading import Event

from pattern.placement import Placement
from workshop_db import connect, initialize, write_transaction
from workshop_http import JsonHandler, serve_local
from workshop_values import canonical_json, conflict, fields, identifier, invalid, missing


SCHEMA = '''
CREATE TABLE IF NOT EXISTS blade (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    sequence INTEGER NOT NULL,
    latest_placement TEXT,
    next_fault TEXT NOT NULL
);
INSERT OR IGNORE INTO blade VALUES (1, 7, NULL, 'normal');
CREATE TABLE IF NOT EXISTS closed_channels (
    channel TEXT PRIMARY KEY NOT NULL,
    mode TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS queued_strikes (
    arrival INTEGER PRIMARY KEY,
    channel TEXT NOT NULL,
    placement TEXT NOT NULL
);
'''


class LostReply(Exception):
    pass


def state(db):
    sequence, placement = db.execute(
        'SELECT sequence, latest_placement FROM blade WHERE singleton = 1'
    ).fetchone()
    latest = None if placement is None else {
        'sequence': sequence, 'placement': json.loads(placement),
    }
    return {'sequence': sequence, 'last_cut': latest}


def _apply(db, placement):
    db.execute('UPDATE blade SET sequence = sequence + 1, latest_placement = ? WHERE singleton = 1',
               (placement,))
    return state(db)['last_cut']


def strike(db, channel, placement):
    encoded = canonical_json(placement)
    with write_transaction(db):
        if db.execute('SELECT 1 FROM closed_channels WHERE channel = ?', (channel,)).fetchone():
            raise conflict('Channel is closed to new arrivals')
        fault = db.execute('SELECT next_fault FROM blade WHERE singleton = 1').fetchone()[0]
        db.execute("UPDATE blade SET next_fault = 'normal' WHERE singleton = 1")
        if fault == 'queue':
            db.execute('INSERT INTO queued_strikes (channel, placement) VALUES (?, ?)',
                       (channel, encoded))
        result = _apply(db, encoded) if fault in ('normal', 'drop_after') else None
    return fault, result


def close_channel(db, channel, mode):
    with write_transaction(db):
        prior = db.execute('SELECT mode FROM closed_channels WHERE channel = ?', (channel,)).fetchone()
        if prior is None:
            db.execute('INSERT INTO closed_channels VALUES (?, ?)', (channel, mode))
        elif prior[0] != mode:
            raise conflict('Channel already closed under a different mode')
        if mode == 'isolate':
            db.execute('DELETE FROM queued_strikes WHERE channel = ?', (channel,))
        pending = db.execute('SELECT 1 FROM queued_strikes WHERE channel = ? LIMIT 1',
                             (channel,)).fetchone()
        return {'channel': channel, 'mode': mode, 'quiescent': pending is None}


def advance(db):
    with write_transaction(db):
        queued = db.execute('SELECT arrival, placement FROM queued_strikes ORDER BY arrival LIMIT 1').fetchone()
        if queued is None:
            return {'cut': None}
        db.execute('DELETE FROM queued_strikes WHERE arrival = ?', (queued[0],))
        return {'cut': _apply(db, queued[1])}


class BladeHandler(JsonHandler):
    def __init__(self, *args, db_path, release_reply, **kwargs):
        self.db_path = db_path
        self.release_reply = release_reply
        super().__init__(*args, **kwargs)

    def do_POST(self):
        try:
            super().do_POST()
        except LostReply:
            self.close_connection = True

    def dispatch(self, method, path, body):
        with closing(connect(self.db_path)) as db:
            if method == 'GET' and path == '/state':
                return state(db)
            if method != 'POST':
                raise missing('Unknown blade endpoint')
            if path == '/strike':
                fields(body, ('channel', 'placement'))
                placement = Placement.read(body['placement']).to_payload()
                fault, result = strike(db, identifier(body['channel'], 'channel'), placement)
                if fault == 'normal':
                    return result
                if fault == 'drop_after':
                    self.release_reply.wait(15)
                raise LostReply
            if path == '/close-channel':
                fields(body, ('channel', 'mode'))
                if body['mode'] not in ('drain', 'isolate'):
                    raise invalid('mode must be drain or isolate')
                return close_channel(db, identifier(body['channel'], 'channel'), body['mode'])
            if path == '/fixture/arm':
                fields(body, ('mode',))
                if body['mode'] not in ('drop_before', 'queue', 'drop_after'):
                    raise invalid('Unknown fixture mode')
                with write_transaction(db):
                    self.release_reply.clear()
                    db.execute('UPDATE blade SET next_fault = ? WHERE singleton = 1', (body['mode'],))
                return {'armed': body['mode']}
            if path == '/fixture/advance':
                fields(body, ())
                return advance(db)
            if path == '/fixture/release-reply':
                fields(body, ())
                self.release_reply.set()
                return {'released': True}
        raise missing('Unknown blade endpoint')


def main():
    parser = argparse.ArgumentParser(description='Run the exercise blade simulator')
    parser.add_argument('--db', required=True)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    with closing(initialize(args.db, (SCHEMA,))):
        pass
    serve_local(partial(BladeHandler, db_path=args.db, release_reply=Event()), args.port)


if __name__ == '__main__':
    main()
