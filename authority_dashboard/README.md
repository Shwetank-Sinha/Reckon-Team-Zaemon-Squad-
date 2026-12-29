# RECKON authority dashboard

On Vercel, the showcase, user dashboard (`/`) and supervisor dashboard (`/authority`) are public demo pages; no password is required. Local development keeps account protection unless `RECKON_PUBLIC_ACCESS=1` is set.

From the repository root, use the same Python environment as RECKON. No additional packages are required.

## Run the Gemini app

The active project showcase is [http://127.0.0.1:3358/showcase](http://127.0.0.1:3358/showcase). It links to employee sign-in and the supervisor dashboard. The root route shows the showcase until an employee is signed in, then opens chat. The supervisor dashboard requires its own sign-in.

If the Gemini server is stopped, run this command from the repository root. It requires `GEMINI_API_KEY` in `.env`.

```powershell
python -m uvicorn backend.main:app --host 127.0.0.1 --port 3358
```

Use [`/login/employee`](http://127.0.0.1:3358/login/employee) for employees and [`/authority`](http://127.0.0.1:3358/authority) for supervisors. The supervisor inbox records all employee turns and displays the employee prompt with RECKON's available reply. Routine turns update silently; blocked attempts and suspected guardrail breaches alone trigger alerts. Desktop alerts require permission and an open dashboard.

Create accounts using the existing Gemini server account store. Each command prompts for a password. Use different browser profiles for different people, as tabs in the same profile share cookies. Authority and employee sessions can coexist, and signing out of one role leaves the other signed in.

```powershell
python -m authority_dashboard admin "Local Reviewer"
python -m authority_dashboard employee "Employee 01"
```

The sign-in and supervisor pages run on the local server. Employee policy work uses the Gemini-powered app and may incur provider charges.

On the loopback Gemini showcase, any username and password creates a local demo identity. That convenience bypass is disabled for non-loopback hosts.

## Explicit offline demo (separate server)

Only run this command when intentionally demonstrating local, no-model answers. It starts a different server on port 3360 and is not the active Gemini app.

```powershell
python -m authority_dashboard.offline
```

The offline server binds to loopback. Both sides of Dual Race use local guardrails, travel context and calculators. They can return identical answers. Baseline searches without a cache. RECKON also uses topic continuity and can reuse exact local questions with matching policy evidence. Local search selects rules and rates from the indexed policy and may miss paraphrases. Zero model tokens are expected. The ledger shows estimates.

The existing `python -m authority_dashboard.demo` command launches the same offline server. Stop with Ctrl+C. Accounts and messages persist across restarts in `private/offline-audit.db` and the separate engine index and ledger use `private/offline.db`. Earlier temporary demo sessions are excluded.

Create separate accounts once. Each command prompts for a password. Use different browser profiles for different people, as tabs in the same profile share cookies. Authority and employee sessions can coexist, and signing out of one role leaves the other signed in.

```powershell
python -m authority_dashboard admin "Local Reviewer"
python -m authority_dashboard employee "Employee 01"
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Use [the dashboard](http://127.0.0.1:8000/authority) or [employee chat](http://127.0.0.1:8000/). Sessions expire after eight hours. The dashboard and sign-in run entirely on the local server. Normal employee chat can use Gemini for policy indexing, query embeddings and generation. This server has its own account database by default.

## Review messages

- The inbox checks the local server every three seconds while open. A browser may delay background tabs. The bell enables optional desktop alerts and a per-tab flag sound. Desktop alerts only contain counts.
- Search by employee name or ID. Select a local calendar day or review status to narrow the counts. The arrows navigate messages in the same employee session. Selecting a message marks it read for that reviewer. A desktop preview alone leaves it unread.
- **Blocked attempt** means the guardrail refused a policy override or private-data request. **Suspected breach** means a matching request lacked a verified refusal or a reply matched a private identifier, salary, unauthorized approval or policy override pattern. Check the evidence and answer before deciding. The checks can miss violations and can flag harmless text.
- Status and notes are shared among reviewers. Saving a note with a status change records both. Clearing chat or resetting the cost ledger preserves the review history.
- **Reset data** starts a fresh inbox for your supervisor account across all filters and devices. Confirming hides earlier messages, notes and flags, including open alerts. New messages that arrive while the dialog is open stay visible. Choose **Reset data → Restore history** to show all earlier activity again. This leaves shared audit records, employee data and other supervisors' views intact.

## Storage and scope

The web app logs completed or failed authenticated chat requests from installation onward. Each Dual Race entry includes all completed answers. Prior shared sessions cannot reliably identify employees and are excluded. Direct engine tests bypass HTTP auditing.

The ignored `authority_dashboard/private/audit.db` contains local accounts, session digests, full messages, replies and review history. Set `RECKON_AUDIT_PATH` in the process environment to choose a different file before launch. Keep it outside public directories. Passwords are salted and hashed with scrypt. SQLite transcripts are plaintext with no automatic expiry. Limit local file access to trusted users. Engine data remains separately in RECKON's existing database. This is a local prototype for fictional data.

Run `python -m unittest authority_dashboard.test_dashboard` for focused offline checks or `python -m unittest discover` for the complete suite.
