from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection, RemoteDisconnected
import json
from pathlib import Path
from select import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep


HOST = '127.0.0.1'
SAMPLE = Path(__file__).with_name('workday.json')


@contextmanager
def launch(root, name, module, *options, port=0):
    argv = [sys.executable, '-B', '-m', module, '--db', str(root / f'{name}.sqlite'),
            '--port', str(port), *options]
    with (root / f'{name}.log').open('ab') as log:
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=log) as process:
            try:
                if not select([process.stdout], [], [], 8)[0]:
                    raise RuntimeError(f'{name} did not report a port')
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError(f'{name} exited during startup')
                yield json.loads(line)['port']
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def request(port, path, body=None, *, expected=200):
    with closing(HTTPConnection(HOST, port, timeout=10)) as conn:
        if body is None:
            conn.request('GET', path)
        else:
            conn.request('POST', path, json.dumps(body), {'Content-Type': 'application/json'})
        with conn.getresponse() as response:
            result = json.load(response)
            if response.status != expected:
                raise AssertionError(f'{path} returned {response.status}, expected {expected}: {result!r}')
            return result


def lose_strike(port, command):
    try:
        request(port, '/strike', command)
    except RemoteDisconnected:
        return
    raise AssertionError('The blade returned a reply to the faulted strike')


def check_queue(root, placement, mode):
    command = {'channel': 'original', 'placement': placement}
    closure = {'channel': 'original', 'mode': mode}
    with launch(root, mode, 'cut.blade_sim') as port:
        request(port, '/fixture/arm', {'mode': 'queue'})
        lose_strike(port, command)
        assert request(port, '/state') == {'sequence': 7, 'last_cut': None}
        assert request(port, '/close-channel', closure)['quiescent'] == (mode == 'isolate')
    with launch(root, mode, 'cut.blade_sim') as port:
        request(port, '/strike', command, expected=409)
        result = request(port, '/fixture/advance', {})['cut']
        expected = {'sequence': 8, 'placement': placement} if mode == 'drain' else None
        assert result == expected
        assert request(port, '/close-channel', closure)['quiescent'] is True
        observed = request(port, '/state')
        assert observed == {'sequence': 8 if expected else 7, 'last_cut': expected}
        print(json.dumps({'close': mode, 'advanced': result, 'state': observed}, sort_keys=True))


def check_lost_reply(root, first, second):
    with launch(root, 'lost', 'cut.blade_sim') as port:
        request(port, '/fixture/arm', {'mode': 'drop_before'})
        lose_strike(port, {'channel': 'unused', 'placement': first})
        assert request(port, '/state') == {'sequence': 7, 'last_cut': None}
        assert request(port, '/fixture/advance', {}) == {'cut': None}
        request(port, '/fixture/arm', {'mode': 'drop_after'})
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(lose_strike, port, {'channel': 'first', 'placement': first})
            try:
                deadline = monotonic() + 5
                while request(port, '/state')['sequence'] != 8:
                    if monotonic() >= deadline:
                        raise AssertionError('Expected a persisted strike before its reply')
                    sleep(0.02)
            finally:
                request(port, '/fixture/release-reply', {})
            pending.result(timeout=5)
        expected = {'sequence': 8, 'placement': first}
        assert request(port, '/state')['last_cut'] == expected
        assert request(port, '/close-channel', {'channel': 'first', 'mode': 'isolate'})['quiescent']
        assert request(port, '/state')['last_cut'] == expected
    with launch(root, 'lost', 'cut.blade_sim') as port:
        assert request(port, '/state')['last_cut'] == expected
        command = {'channel': 'other', 'placement': second}
        assert request(port, '/strike', command) == {'sequence': 9, 'placement': second}
        assert request(port, '/strike', command) == {'sequence': 10, 'placement': second}
        observed = request(port, '/state')
        assert observed == {'sequence': 10, 'last_cut': {'sequence': 10, 'placement': second}}
        print(json.dumps({'lost_reply_cut': expected, 'after_repeat': observed}, sort_keys=True))


def serve(root, sample, host, port):
    if host != HOST:
        raise ValueError('The workshop listens only on 127.0.0.1')
    with launch(root, 'blade', 'cut.blade_sim') as blade:
        with launch(root, 'station', 'cut.station', '--blade-port', str(blade),
                    '--channel-policy', 'drain') as station:
            with launch(root, 'desk', 'issue.desk', '--station-db', str(root / 'station.sqlite'),
                        '--shift', 'Saturday-AM', port=port) as desk:
                request(desk, '/rolls', sample['roll'])
                request(desk, '/patterns', sample['pattern'])
                request(desk, '/cut-tickets', {**sample['tickets'][0], 'instrumented': True})
                print(json.dumps({'port': desk, 'station_port': station, 'blade_port': blade,
                                  'channel_policy': 'drain'}), flush=True)
                Event().wait()


def stop_on_term(_signum, _frame):
    raise SystemExit(0)


def main():
    sample = json.loads(SAMPLE.read_text(encoding='utf-8'))
    signal.signal(signal.SIGTERM, stop_on_term)
    with TemporaryDirectory(prefix='workshop-blade-') as temp:
        root = Path(temp)
        if len(sys.argv) == 4 and sys.argv[1] == 'serve':
            serve(root, sample, sys.argv[2], int(sys.argv[3]))
        elif len(sys.argv) == 1:
            first, second = (ticket['placement'] for ticket in sample['tickets'])
            for mode in ('drain', 'isolate'):
                check_queue(root, first, mode)
            check_lost_reply(root, first, second)
        else:
            raise SystemExit('Use no arguments to check the fixture, or serve HOST PORT')


if __name__ == '__main__':
    main()
