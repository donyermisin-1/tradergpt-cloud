-- One revisioned, encrypted document. Only Render can decrypt it.
CREATE TABLE IF NOT EXISTS state (
  id INTEGER NOT NULL PRIMARY KEY CHECK (id = 1),
  client_hash TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0,
  ciphertext TEXT
);

-- Operational heartbeat only. No subscriber IDs, prices, or secrets.
CREATE TABLE IF NOT EXISTS heartbeat (
  kind TEXT PRIMARY KEY NOT NULL,
  started INTEGER NOT NULL,
  finished INTEGER,
  result TEXT NOT NULL,
  slot INTEGER
);
