# SemakDulu

SemakDulu helps Malaysian SMEs review supplier bank-account changes before creating payment instructions. The Reader extracts evidence, the backend applies payment rules, and authorised people verify changes. The prototype uses synthetic data and generates a manual payment list and a generic CSV.

Built by the SemakDulu hackathon team, with contributions across payment policy, the Reader, the workspace, evaluation, and demo integration.

See the [architecture summary](docs/architecture.md) and [Reader evaluation notes](evaluation/README.md).

## Run the workspace and synthetic API

Run these commands from the repository root in PowerShell with Python 3.12
on your PATH. Check that `python --version` reports 3.12 before creating the
virtual environment. If it reports a different version, use the full path to
your Python 3.12 executable for the virtual-environment creation command.
Enter two distinct local demo passwords when prompted. These commands set process environment variables in the current server terminal. `.env.example` lists the supported settings. The application does not automatically load a `.env` file.

The controlled Reader supports the built-in fraud message. The legitimate scenario requires live mode.

```powershell
python --version
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
$env:SEMAKDULU_CLERK_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Clerk demo password' -AsSecureString)).Password
$env:SEMAKDULU_OWNER_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Owner demo password' -AsSecureString)).Password
if (-not $env:SEMAKDULU_CLERK_PASSWORD -or -not $env:SEMAKDULU_OWNER_PASSWORD -or $env:SEMAKDULU_CLERK_PASSWORD -ceq $env:SEMAKDULU_OWNER_PASSWORD) {
    throw "Enter two distinct demo passwords."
}
$env:SEMAKDULU_READER_MODE = "controlled"
.venv/Scripts/python.exe -m uvicorn workspace:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/workspace/` and sign in as `clerk` or `owner`.
The root URL redirects there. Check `MAIL-001` in **Supplier emails**, then
compare **Held payments** and **Approved payments**. API documentation is
available at `/docs`. The controlled result
is labelled in the workspace, the analysis response header and the audit log.
If port 8000 is already in use, choose another `--port` and use it in the URL.

To use the live Reader, set `SEMAKDULU_READER_MODE=live` and provide
`OPENAI_API_KEY` in the server process environment. The evaluated default
model is `gpt-4.1-mini`. Restart the same `workspace:app` server after
changing Reader modes. In Supplier emails, **Check email** shows **Live AI**,
**Controlled demo**, or **Replay** as reported by the API. A Reader failure
leaves affected payments blocked for review. The backend stores synthetic
state in `semakdulu.sqlite` by default. Set
`$env:SEMAKDULU_DB = "$env:TEMP/semakdulu-demo-$([guid]::NewGuid()).sqlite"`
before startup if you want a fresh, separate database.

The verification endpoint records a simulated callback. A denied request and
an unresolved evidence review remain blocked. The owner can reset synthetic
demo state. Generated outputs become stale after relevant state changes, and
downloaded CSVs cannot be recalled.

### Live browser demo

Set distinct `SEMAKDULU_CLERK_PASSWORD` and `SEMAKDULU_OWNER_PASSWORD` values
in the server terminal. Live mode requires outbound access to the OpenAI API.
Enter the OpenAI API key at the prompt if it is absent from the server terminal. Start the same-origin workspace in live mode.

```powershell
if (-not $env:OPENAI_API_KEY) {
    $env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'OpenAI API key' -AsSecureString)).Password
}
$env:OPENAI_MODEL = "gpt-4.1-mini"
$env:SEMAKDULU_READER_MODE = "live"
.venv/Scripts/python.exe -m uvicorn workspace:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/workspace/`. The owner's **Overview** has
**Start fraud demo** and **Start legitimate demo**. Each button replaces the
active synthetic mailbox, invoice queue and verification state, and stales
old payment snapshots. The audit history remains available.

**Fraud**

1. As owner, choose **Start fraud demo** and confirm. Switch to **clerk**.
2. In **Supplier emails**, open **Updated remittance account** (`MAIL-001`).
   Click **Check email**, confirm the result shows **Live AI**, then open
   **Review change request**.
3. The comparison shows vendor master `000001`, email proposal `009999`,
   and simulated MyInvois account `000001` with **Matches**. That status
   compares the invoice account with the vendor master.
4. Use the trusted contact displayed in the callback form. For this
   simulated scenario choose **Denied the change** and **Save callback result**.
   Confirm **Change rejected** and that `SD-DEMO-001` remains in **Held
   payments**. In **Approved payments**, verify the manual list and a new
   **Download bulk payment CSV** both exclude it.

**Legitimate change**

1. Switch to **owner**, return to **Overview**, choose **Start legitimate
   demo**, and confirm. Switch to **clerk**. In **Supplier emails**, select
   **Legitimate bank account change** (`MAIL-002`) and click **Check email**.
   Confirm **Live AI** and open **Review change request**.
2. The comparison shows vendor master `000001`, email proposal `008888`,
   and **Unavailable** for the simulated invoice account and comparison.
   Use the displayed trusted contact and choose **Confirmed the new
   account**. Enter `008888` and `BANK-A`, then save the callback result.
3. Confirm **Awaiting owner approval**. Check that `SD-DEMO-001` remains in
   **Held payments** and is absent from the manual list and a fresh CSV.
4. Switch to **owner**. Reopen the request under **Bank account changes**,
   click **Approve bank account change**, and confirm **Change approved**.
   Verify the fresh manual list and CSV both include `SD-DEMO-001` for
   RM48,000 to `008888` at `BANK-A`. In **Activity log**, check **CALLBACK
   RECORDED** by the clerk and **CHANGE APPROVED** by the owner for the
   same request.

### Evidence and payment integration

The API exposes no mailbox, invoice or invoice-document edit endpoint. Intake
uses the synthetic seed, and the authorised demo reset replaces that data and
invalidates existing payment snapshots. Approval advances the matching
pinned invoice and keeps its original analysis revision immutable.

An integration that edits evidence must use one backend transaction to
append an immutable revision, place review holds on the previous and new
supplier scopes, and invalidate payment snapshots. Use buyer-wide review if
the new supplier cannot be resolved. Direct edits to the SQLite file are
unsupported.

Both payment endpoints reconcile current approval evidence for fresh and
saved output requests. A detected mismatch is recorded and held before any
rows are returned. A stale saved output returns HTTP 409 with
`STALE_OUTPUT`. A later restoration of the original values leaves the
review hold active. The export check sees committed evidence at request
time, so transient direct edits reverted before a check are outside this
protection. Scoped review recovery is deferred.

### Prototype limits

- The mailbox, MyInvois documents, supplier contact history and callbacks
  are synthetic. The workspace does not send or control bank transfers.
  The CSV is a generic prototype export.
- Use synthetic messages only. In live mode the Reader sends email content
  and sender metadata to OpenAI. Detection can miss unfamiliar wording or
  flag benign messages. Review and approval decisions stay in the backend.
- The demo uses local HTTP and demo accounts. Audit chaining can show edits
  within the retained chain. External anchoring is deferred.

### Regression suite

```powershell
.venv/Scripts/python.exe -m pytest -ra -p no:cacheprovider --basetemp="$env:TEMP/semakdulu-tests-$([guid]::NewGuid())"
```

For the full credentialed run, set `SEMAKDULU_LIVE_READER=1` and supply
`OPENAI_API_KEY` in the same terminal before running that command.

### Live Reader checks

In a PowerShell terminal with `OPENAI_API_KEY` already set, run these checks
through the authenticated backend against fresh synthetic databases. The
three live cases call OpenAI. The two failure cases stub the provider and
exercise the same live-mode backend path.

```powershell
if (-not $env:OPENAI_API_KEY) { throw "Set OPENAI_API_KEY in this terminal first." }
$env:OPENAI_MODEL = "gpt-4.1-mini"
$env:SEMAKDULU_LIVE_READER = "1"
.venv/Scripts/python.exe -m pytest -q -rs -p no:cacheprovider tests/test_live_backend.py tests/test_demo_scenarios.py::test_legitimate_demo_with_real_reader --basetemp="$env:TEMP/semakdulu-live-$([guid]::NewGuid())"
```
