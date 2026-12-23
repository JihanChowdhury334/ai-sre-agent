# 0005: Keep incidents in SQLite

**Context.** The API has to remember incidents across restarts, and must never run one fix twice.

**Decision.** One SQLite file. The database enforces the two rules that matter: a partial unique index allows one
open incident per alert, and a decision is an `UPDATE ... WHERE status = 'awaiting_approval'`, so only the first
one changes a row. A test sends 20 approvals at once and checks that the fix runs once.

**Alternatives.** The shop's Postgres is already running, but the tool that repairs an outage should not depend on
the database that may be down. Keeping incidents in memory loses pending approvals on a restart.

**Cost.** One API process at a time. Running several would mean moving to a separate Postgres; both rules work the
same way there.
