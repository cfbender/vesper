# Move a Rust Vesper database to native Vesper

> [!WARNING]
> **The published image now runs Blood, not Rust. Do not perform a normal pull-and-restart upgrade on an existing Rust installation.** Stop the old server and follow this offline procedure first. Blood uses `vesper-native.db`; renaming `vesper.db` does not convert it. Keep the original database and old image digest: rollback cannot use the Blood database or recover post-cutover changes automatically.

This is a one-time, offline conversion, not an in-place upgrade or a sync.
Use Python 3.9+ with the standard `sqlite3` module and SQLite 3.22+ on Linux.
Only `migrate.py` needs to go into a migration image. The native runtime does
not need Python or Rust. Rust and React have been removed from the current
build; use the old server's pinned revision when consulting its implementation.
The root `Dockerfile` retains the `migration` and `tests` targets.

## Cutover

1. Validate the native configuration separately. Keep the same machine, service
   and check IDs. Disable outbound notifications during verification. Stop both
   daemons and let any in-flight deliveries finish. Keep the Rust database and a
   backup for rollback. Do not let Rust write after taking the final snapshot.
2. Use the cleanly closed Rust v1/v2 database or a **completed SQLite backup**
   (for example, the SQLite shell's `.backup` into a fresh path). Never copy
   just the main file of a WAL database. Never delete sidecars to pass validation.
   The tool refuses adjacent `-wal`, `-shm` or `-journal` files, even empty ones.
   Mount the whole source directory read-only, not just the database file.
   Immutable reads cannot detect missing WAL contents or safely follow a writer.
3. Choose a fresh destination in an existing private, writable directory on a
   filesystem supporting hard links. For `serve`, the filename must be
   `$VESPER_DATA_DIR/vesper-native.db`. Run as the runtime user (output mode 0600).

   ```sh
   python3 native/migrate.py /backup/rust.db /new-data/vesper-native.db
   # If there are live delivery marks or unexpired retry/backoff deadlines:
   python3 native/migrate.py /backup/rust.db /new-data/vesper-native.db --recipient-map /private/keys.txt
   ```

   Alternatively, build the [migration image](README.md#build-the-linux-amd64-containers).
   Give UID 10001 read access to the backup and write access to the new directory:

   ```sh
   docker run --rm --network none --read-only --cap-drop ALL \
     -v /backup:/backup:ro -v /new-data:/data vesper:migrate \
     /backup/rust.db /data/vesper-native.db
   ```

   For recipient mapping, mount the private file read-only and append
   `--recipient-map /path/inside/container`. A nonzero exit means **do not cut over**. The tool
   checks schema and integrity, converts in a private directory, closes and
   publishes the checked database by atomic no-replace link. Existing files,
   symlinks and destination SQLite sidecars are refused. Do not run another
   process against the destination until the command finishes.
4. Compare sample, hourly, incident, audit and delivery counts; inspect open
   outages, acknowledgements, silences and pending recoveries. Start native with
   the intended configuration and notifications disabled. Missing services can
   cause native to close incidents. Check fresh readings before re-enabling
   delivery. To roll back, stop native first and point Rust at its **original**
   database. Changes after cutover, including new delivery marks, do not flow
   back. Reconcile those manually before allowing Rust to notify again.

## Recipient keys and replay protection

The former Rust server's `crates/engine/src/notify.rs` stores `channel:16hex` (first eight SHA-256
bytes over newline-joined destination **values**). `delivery_identity.blood`
uses `channel:64hex` (full SHA-256 over provider kind and ordered `key=value`
lines). The old digest cannot be translated from SQLite alone. Matching only
the channel name could send a recovery to a different destination.

The converter refuses to publish without an explicit one-to-one mapping for
each sent outage without a recovery mark (including already resolved incidents)
and any unexpired retry/backoff. To inventory the Rust keys, query the backup:

```sql
SELECT DISTINCT recipient FROM deliveries WHERE recovery_sent_at IS NULL;
SELECT recipient, retry_after_until, backoff_until, rejected_revision FROM telegram_channel;
```

Use one whitespace-separated `rust_key native_key` pair per line in a private
UTF-8 file. Blank lines and `#` comment lines are allowed. Verify **both** keys
against the same resolved destination, including defaults, lists, and secret
values, using the two implementations above. For a `webhook` with channel ID
`hook`, this example produces one line without putting the URL on the command
line (run locally in a private terminal; protect the output):

```python
from getpass import getpass
from hashlib import sha256
url = getpass('Resolved webhook URL: ').strip()
print('hook:' + sha256(url.encode()).hexdigest()[:16],
      'hook:' + sha256(('webhook\nurl=' + url).encode()).hexdigest())
```

The converter checks format, uniqueness and source membership, **not** the
destination configuration. Never guess or supply dummy keys. If unsure, drain
pending notifications and resolve incidents under Rust before taking the final
backup. Completed unmapped history retains its original Rust keys. New or
incorrectly mapped recipients may receive a new Down; acknowledgements suppress
reminders, not initial delivery. Due reminders and outstanding recoveries can
send immediately. No migration can detect an accepted but unrecorded request.

## What carries over

- Retained raw samples (including milliseconds), v2 hourly aggregates **without
  recounting samples**, and check transitions, including heartbeat deadline
  events without fabricated samples. For v1, rollups and approximate changes are
  reconstructed from retained samples only. Other native integer times use UTC
  seconds; silence and retry deadlines round up.
- IDs, open and resolved incidents, incident events, audit, silences, and both
  acknowledgement tables. `rust_incident_details` archives original service
  names, resolution reasons and correlations; native displays current config
  names and derives dependencies itself.
- Accepted Down/reminder/recovery marks, derived alert summaries, retry deadlines
  and exponential backoff. Rejected revisions are copied but **will not block a
  different native config revision**: Rust hashes the configuration tree and
  native hashes its rendered source. Review rejected channels before enabling
  them. Channel diagnostics, last success, failed attempts and Rust `meta` are
  not imported.
- Rust does not record native probe definitions or structured HTTP/TCP codes.
  Unknown codes are zero; push codes use Rust's heartbeat messages. Historical
  health and streaks are best effort from transitions, samples and matching
  latest check state. Imported readings start stale; new evidence restarts
  threshold counting. Scheduling and heartbeat deadlines restart. No config,
  credentials, icons or other files are migrated.

For CI, after building `native/native`, run `python3 native/migration_smoke.py`
from the repository root. It uses retained legacy-schema fixtures,
temporary files and a loopback probe/webhook only. The root image's `tests`
target also runs it; building the separate `migration` target does not require
the removed Rust source tree or a Rust compiler.
