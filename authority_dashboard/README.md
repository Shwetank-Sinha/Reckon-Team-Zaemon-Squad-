# RECKON authority dashboard

From the repository root, use the same Python environment as RECKON. No additional packages are required.

## Run offline

```powershell
python -m authority_dashboard.offline
```

1. Open [the review inbox](http://127.0.0.1:3360/authority). On the first run, choose an authority name and password of at least 12 characters. The first local user to finish setup becomes the reviewer. Setup closes after that.
2. Choose **Add employee**. Set a unique account name and password for each employee.
3. Sign in at [employee chat](http://127.0.0.1:3360/). The inbox starts empty and updates when an employee sends a message.

The offline server binds to loopback. It uses local guardrails, calculators and ranked excerpts from the current policy file. Search returns quoted rules and can miss paraphrases. The existing `python -m authority_dashboard.demo` command launches the same server. Stop with Ctrl+C. Accounts and messages persist across restarts in `private/offline-audit.db` and the separate engine index and ledger use `private/offline.db`. Earlier temporary demo sessions are excluded.

## Run with Gemini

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

## Storage and scope

The web app logs completed or failed authenticated chat requests from installation onward. Each Dual Race entry includes all completed answers. Prior shared sessions cannot reliably identify employees and are excluded. Direct engine tests bypass HTTP auditing.

The ignored `authority_dashboard/private/audit.db` contains local accounts, session digests, full messages, replies and review history. Set `RECKON_AUDIT_PATH` in the process environment to choose a different file before launch. Keep it outside public directories. Passwords are salted and hashed with scrypt. SQLite transcripts are plaintext with no automatic expiry. Limit local file access to trusted users. Engine data remains separately in RECKON's existing database. This is a local prototype for fictional data.

Run `python -m unittest authority_dashboard.test_dashboard` for focused offline checks or `python -m unittest discover` for the complete suite.
