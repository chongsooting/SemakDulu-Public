# SemakDulu — Verify Before You Pay

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](#technology-stack)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](#technology-stack)
[![Controlled Demo](https://img.shields.io/badge/Demo-Controlled-9A3412)](#demo-walkthrough)
[![Regression 151 passed](https://img.shields.io/badge/Regression-151_passed-16803C)](#regression-results)

SemakDulu helps Malaysian SME finance teams verify supplier bank-account changes before preparing payment instructions. It keeps affected invoices out of the approved manual list and bulk CSV while eligible invoices can move forward.

> **AI reads. Rules decide. Humans verify.**

![SemakDulu payment overview with RM48,000 held and RM126,500 eligible](docs/screenshots/01_Overview.png)

*The synthetic dashboard shows **RM48,000 held** on one invoice and **RM126,500 eligible** across three other invoices. All screenshots were captured after the hackathon in Controlled Demo mode using synthetic data.*

Built for the **Sea × OpenAI Regional Codex Hackathon Malaysia** on **5 December 2026**. The SemakDulu team was selected as one of 40 shortlisted teams for the event. [Organiser event listing](https://luma.com/rugks7th)

## Team & Contributors

**Team Vanguards**

| Contributor | Contributions |
| --- | --- |
| [Chong Soo Ting](https://github.com/chongsooting) | System architecture, backend, security and integration |
| [Elysia Jewel](https://github.com/Elysia-Jewel) | AI logic, evidence extraction and evaluation |
| [Nicole](https://github.com/NicoleChin05) | UI/UX, frontend and pitching |

This public repository uses fresh Git history to protect contributor privacy. The original development history and individual contributions remain preserved in the private competition repository. This showcase includes synthetic data and reviewed documentation and screenshots.

## The problem

A supplier email can reference a genuine invoice and still direct the next payment to a different bank account. The risk carries into the accounting handoff when a clerk copies payment details into a bank portal or prepares a batch file.

In one discovery interview, an anonymous Malaysian small business described using accounting-generated payment lists and making bank transfers individually. That workflow shaped the decision to support manual payment instructions alongside bulk CSV export.

## What SemakDulu does

| Capability | How it works |
| --- | --- |
| **Read and compare evidence** | The Reader returns structured claims about the supplier message. The review screen compares the proposed account with the verified vendor record and available simulated MyInvois account evidence. |
| **Enforce a payment hold** | Backend rules flag changed or unresolved account evidence. Both approved payment outputs use the same eligibility checks. Affected invoices stay out of both outputs while other eligible invoices can proceed. |
| **Verify a change with two people** | A clerk records a simulated callback using a previously verified supplier contact. A different authorised owner must approve the exact verified request before the vendor account is updated and the applicable hold is released. |
| **Make decisions traceable** | The activity log records analysis, callbacks, approvals, and output generation in a hash chain. Relevant evidence changes can invalidate saved output snapshots. |

SemakDulu’s distinguishing feature is **enforcement at the point where payment instructions are generated**. The review decision follows the invoice into both payment workflows, including the manual transfers that informed the prototype. A hold still applies to the affected supplier when an open invoice refers to the old verified account.

## Demo walkthrough

Controlled Demo uses a fixed Reader result for the built-in fraud message. The screenshots show the working backend workflow with that result and no live model call. The live Reader setup is below.

| Supplier email | Reader result |
| --- | --- |
| ![Synthetic supplier email requesting a new remittance account](docs/screenshots/02_Supplier_Email.png) | ![Controlled Reader result showing the payment on hold](docs/screenshots/03_AI_Analysis.png) |
| The synthetic email asks the clerk to use a new account and contains a different reply-to address. | The built-in Reader result leads to a review for an unverified account change. |
| **Evidence comparison** | **Payment protection** |
| ![Verified vendor, proposed email and simulated MyInvois accounts compared](docs/screenshots/04_Evidence_Comparison.png) | ![Invoice queue with one held invoice and three eligible invoices](docs/screenshots/05_Payment_Protection.png) |
| The simulated invoice matches the vendor master. The proposed email account differs, so the request still needs a callback. | The invoice queue shows the affected invoice on hold and three verified invoices ready to pay. |
| **Approved payments** | **Human verification** |
| ![Approved manual payment instructions and the bulk CSV download action](docs/screenshots/06_Approved_Payments.png) | ![Rejected bank account change after the clerk recorded the callback outcome](docs/screenshots/07_Human_Verification.png) |
| The manual list contains the three eligible invoices. The bulk CSV uses the same backend eligibility rules. | After the clerk records that the supplier denied the change, the request is rejected and the invoice stays held. |

**Activity log**

![Activity log with analysis, output generation and a denied callback event with hashes](docs/screenshots/08_Activity_Log.png)

The log shows analysis, output generation, and the denied callback. The expanded callback event exposes its previous and current event hashes for inspection.

## System architecture

```mermaid
flowchart TD
    UI["Browser workspace<br/>Clerk and owner"] --> API["FastAPI<br/>Session and role checks"]
    API --> READER["Reader orchestration<br/>Structured output validation"]
    READER <-->|Controlled Demo| FIXED["Fixed fixture result"]
    READER <-->|Live mode only| OPENAI["OpenAI Responses API"]
    READER -->|Validated claims or failure| POLICY["Deterministic policy<br/>Account comparison and holds"]

    SEED["Synthetic mailbox, supplier data<br/>and simulated MyInvois adapter"] --> DB[("SQLite<br/>Evidence, payment state, snapshots and audit events")]
    DB -->|Message and sender metadata| READER
    POLICY <-->|Evidence, decisions and holds| DB

    API --> VERIFY["Human verification<br/>Clerk callback, then owner approval"]
    VERIFY <-->|Trusted contact, request version and decision| DB

    API --> ELIGIBILITY["Shared payment eligibility"]
    DB -->|Current state and holds| ELIGIBILITY
    ELIGIBILITY --> MANUAL["Approved manual payment list"]
    ELIGIBILITY --> CSV["Generic bulk-payment CSV"]
```

See the [architecture notes](docs/architecture.md) and the [Reader evaluation notes](evaluation/README.md) for more detail.

## Technology stack

| Layer | Implementation |
| --- | --- |
| Workspace | Same-origin HTML, CSS, and vanilla JavaScript |
| Server | Python 3.12, FastAPI, and Uvicorn |
| Evidence | Pydantic validation, an optional live OpenAI Reader, and a fixed Controlled Demo fixture |
| State | SQLite for vendors, evidence, holds, approvals, output snapshots, and hash-chained events |
| Verification | pytest and HTTPX against the local API |

## Regression results

The post-hackathon regression run on the sanitised publication copy reported **151 passed, 0 failed, and 4 skipped**. The four skips were credentialed live OpenAI checks. The controlled workspace and authenticated API also passed a separate smoke test.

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
The root URL redirects there. To reproduce the screenshot walkthrough, sign
in as `owner`, select **Start fraud demo**, and confirm the reset. Switch to
`clerk`, open `MAIL-001` in **Supplier emails**, and choose **Check email**.
Compare **Held payments** and **Approved payments**. API documentation is
available at `/docs`. The workspace, analysis response header, and audit
records identify the controlled Reader result.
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
