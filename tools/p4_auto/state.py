"""Transactional scheduler and append-only action state for a new workspace."""
import hashlib
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from model import canonical, require


class Busy(ValueError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def stage_clock(start, finish):
    require(start >= 0 and finish >= start, 'monotonic clock moved backward')
    return finish - start


class State:
    def __init__(self, directory, config):
        self.directory = directory
        self.config = config
        self.key = hashlib.sha256(canonical(config).encode()).hexdigest()

    @contextmanager
    def transaction(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.directory / 'state.sqlite3', timeout=0, isolation_level=None)
        try:
            try:
                db.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as exc:
                if getattr(exc, 'sqlite_errorcode', None) == 5 or 'locked' in str(exc):
                    raise Busy('another executor owns this workspace') from exc
                raise
            db.execute('CREATE TABLE IF NOT EXISTS plan (digest TEXT PRIMARY KEY)')
            db.execute('''CREATE TABLE IF NOT EXISTS slots
                          (slot INTEGER PRIMARY KEY, claimed TEXT, reviewed TEXT, evidence TEXT)''')
            db.execute('''CREATE TABLE IF NOT EXISTS intents
                          (slot INTEGER, action TEXT, original_id TEXT, started TEXT,
                           start_ns INTEGER, PRIMARY KEY(slot,action), UNIQUE(original_id,action))''')
            db.execute('''CREATE TABLE IF NOT EXISTS outcomes
                          (slot INTEGER, action TEXT, ended TEXT, elapsed_ns INTEGER,
                           exit_code INTEGER, evidence TEXT, PRIMARY KEY(slot,action))''')
            row = db.execute('SELECT digest FROM plan').fetchone()
            if row is None:
                db.execute('INSERT INTO plan VALUES (?)', (self.key,))
            else:
                require(row[0] == self.key, 'plan content changed')
            yield db
            db.execute('COMMIT')
        finally:
            db.close()

    def claim(self, slot):
        require(1 <= slot <= len(self.config['slots']), 'slot outside plan')
        with self.transaction() as db:
            next_slot = db.execute('SELECT count(*) FROM slots WHERE reviewed IS NOT NULL').fetchone()[0] + 1
            require(slot == next_slot, 'previous slot awaits A review')
            require(db.execute('SELECT 1 FROM slots WHERE slot=?', (slot,)).fetchone() is None,
                    'slot already claimed, inspect resume')
            db.execute('INSERT INTO slots(slot,claimed) VALUES (?,?)', (slot, utc_now()))

    def review(self, slot, evidence):
        with self.transaction() as db:
            pending = db.execute('''SELECT 1 FROM intents i LEFT JOIN outcomes o
                                    USING(slot,action) WHERE i.slot=? AND o.ended IS NULL''', (slot,)).fetchone()
            require(pending is None, 'unresolved intent: reconcile original identity')
            updated = db.execute('UPDATE slots SET reviewed=?, evidence=? WHERE slot=? AND reviewed IS NULL',
                                 (utc_now(), evidence, slot))
            require(updated.rowcount == 1, 'slot unclaimed or already reviewed')

    def intent(self, slot, action, original_id):
        """Safety primitive for a future authorized executor. No dispatch callback."""
        require(action in ('upload', 'flash', 'reboot') and isinstance(original_id, str)
                and bool(original_id.strip()), 'invalid action identity')
        with self.transaction() as db:
            require(db.execute('SELECT 1 FROM slots WHERE slot=? AND reviewed IS NULL', (slot,)).fetchone(),
                    'slot is not active')
            try:
                db.execute('INSERT INTO intents VALUES (?,?,?,?,?)',
                           (slot, action, original_id, utc_now(), time.monotonic_ns()))
            except sqlite3.IntegrityError as exc:
                raise ValueError('existing intent: reconcile original identity') from exc

    def result(self, slot, action, exit_code, evidence, elapsed_ns):
        require(type(exit_code) is int and evidence and type(elapsed_ns) is int and elapsed_ns >= 0,
                'result needs elapsed time, exit code and evidence')
        with self.transaction() as db:
            require(db.execute('SELECT 1 FROM intents WHERE slot=? AND action=?', (slot, action)).fetchone(),
                    'no original intent')
            try:
                db.execute('INSERT INTO outcomes VALUES (?,?,?,?,?,?)',
                           (slot, action, utc_now(), elapsed_ns, exit_code, evidence))
            except sqlite3.IntegrityError as exc:
                raise ValueError('result already recorded') from exc

    def snapshot(self):
        path = self.directory / 'state.sqlite3'
        if not path.exists():
            return dict(state='empty', intents=[])
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN')
            require(db.execute('SELECT digest FROM plan').fetchone()[0] == self.key, 'plan content changed')
            slots = [dict(row) for row in db.execute('SELECT * FROM slots ORDER BY slot')]
            rows = db.execute('''SELECT i.*, o.exit_code, o.evidence, o.ended, o.elapsed_ns
                               FROM intents i LEFT JOIN outcomes o
                               USING(slot,action) ORDER BY slot,action''')
            intents = [dict(row) for row in rows]
            return dict(state='review-only' if any(row['ended'] is None for row in intents) else 'recorded',
                        slots=slots, intents=intents)
        finally:
            db.close()
