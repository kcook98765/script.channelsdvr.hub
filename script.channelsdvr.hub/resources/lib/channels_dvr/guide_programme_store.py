"""Immutable programme revisions for worker-owned exact Guide observations."""
from hashlib import sha256
import json

# A tagged observation is invisible to older preview readers. They can still
# prune or replace it through the unchanged blocks/attempts foreign keys.
OBSERVED = 'CASE WHEN b.observed < 0 THEN -1 - b.observed ELSE b.observed END'

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS guide_programmes (
        id INTEGER PRIMARY KEY, fingerprint BLOB NOT NULL,
        scope TEXT NOT NULL, source TEXT NOT NULL, program TEXT NOT NULL,
        title TEXT NOT NULL, synopsis TEXT NOT NULL, search_key TEXT NOT NULL,
        poster TEXT NOT NULL, details TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS guide_programme_fingerprint
       ON guide_programmes(fingerprint)""",
    """CREATE TABLE IF NOT EXISTS guide_programme_airings (
        block INTEGER NOT NULL REFERENCES blocks(start) ON DELETE CASCADE,
        part INTEGER NOT NULL CHECK(part IN (0,1)),
        source TEXT NOT NULL, channel TEXT NOT NULL, program TEXT NOT NULL,
        start INTEGER NOT NULL, stop INTEGER NOT NULL, feed_position INTEGER,
        programme INTEGER NOT NULL REFERENCES guide_programmes(id),
        PRIMARY KEY(block,part,source,channel,program,start)
    ) WITHOUT ROWID""",
    """CREATE INDEX IF NOT EXISTS guide_programme_references
       ON guide_programme_airings(programme)""",
    """CREATE TRIGGER IF NOT EXISTS guide_programme_retire
       AFTER DELETE ON guide_programme_airings BEGIN
         DELETE FROM guide_programmes WHERE id=OLD.programme AND NOT EXISTS
           (SELECT 1 FROM guide_programme_airings WHERE programme=OLD.programme);
       END""",
)

ROWS = 'guide_programme_airings'
JOIN = ' JOIN guide_programmes AS p ON p.id=a.programme'


def tagged(db, block):
    return db.execute('SELECT observed<0 FROM blocks WHERE start=? AND start<0', (block,)).fetchone() == (1,)


def initialize(db):
    for statement in _SCHEMA:
        db.execute(statement)


def _fingerprint(facts):
    return sha256(json.dumps(facts, ensure_ascii=True, separators=(',', ':')).encode('ascii')).digest()


def _intern(db, facts):
    fingerprint = _fingerprint(facts)
    for row in db.execute('SELECT id,scope,source,program,title,synopsis,search_key,poster,details '
                          'FROM guide_programmes WHERE fingerprint=?', (fingerprint,)):
        if row[1:] == facts:
            return row[0]
    return db.execute('INSERT INTO guide_programmes VALUES (NULL,?,?,?,?,?,?,?,?,?)',
                      (fingerprint, *facts)).lastrowid


class SlotWriter:
    def __init__(self, db, block, scope):
        self.db = db
        self.block = block
        self.scope = scope
        self.identities = {}

    def insert_rows(self, part, rows):
        def parameters():
            for source, channel, program, start, stop, title, synopsis, search, position, poster, details in rows:
                facts = (self.scope, source, program, title, synopsis, search, poster, details)
                ident = self.identities.get(facts)
                if ident is None:
                    ident = self.identities[facts] = _intern(self.db, facts)
                yield self.block, part, source, channel, program, start, stop, position, ident

        self.db.executemany('INSERT INTO guide_programme_airings VALUES (?,?,?,?,?,?,?,?,?)', parameters())


def details(event):
    facts = event.facts
    optional = (event.episode_title, event.content_rating, event.quality_rating, facts.kind,
                facts.release_year, facts.season, facts.episode, facts.genres, facts.cast,
                facts.directors, facts.description, facts.pass_match.series_id, event.archive_episode)
    namespace = (event.channel.namespace,)
    if any(value is not None and value != '' and value != () for value in optional):
        namespace += optional
    return json.dumps(namespace, ensure_ascii=True, separators=(',', ':'), allow_nan=False)
