<div align="center">

<img src="assets/logo.svg" alt="RegTrace logo" width="120" />

# RegTrace

**Know which commit broke your test, and why.**
A regression tracing system for student teams. It watches a GitHub repository, finds the guilty commit, and explains the cause with an AI that runs on your own computer.

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-web-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-sandbox-2496ED?logo=docker&logoColor=white)
![Ollama](https://img.shields.io/badge/Ollama-Qwen2.5--Coder%201.5B-000000?logo=ollama&logoColor=white)
![pytest](https://img.shields.io/badge/tested%20with-pytest-0A9EDC?logo=pytest&logoColor=white)

[Screenshots](#-screenshots) · [Example](#-a-real-example) · [Features](#-features) · [How it works](#-how-it-works) · [Results](#-results) · [Getting started](#-getting-started) · [Security](#-security-and-privacy) · [Limits](#-known-limits)

</div>

---

## 📸 Screenshots

<div align="center">
<table>
  <tr>
    <td align="center"><img src="docs/screenshots/cases.png" width="420" alt="List of regression cases" /><br /><sub><b>Cases</b>: every broken test, open or fixed</sub></td>
    <td align="center"><img src="docs/screenshots/case-detail.png" width="420" alt="One case in detail" /><br /><sub><b>Case detail</b>: guilty commit, explanation and evidence</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/dashboard.png" width="420" alt="Dashboard" /><br /><sub><b>Dashboard</b>: your errors and your team's errors</sub></td>
    <td align="center"><img src="docs/screenshots/dashboard-dark.png" width="420" alt="Dashboard in dark mode" /><br /><sub><b>Dark mode</b> on every screen</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/connect-repository.png" width="420" alt="Connect a repository" /><br /><sub><b>Connect a repository</b> and pick the branch to watch</sub></td>
    <td align="center"><img src="docs/screenshots/report-regression.png" width="420" alt="Report a regression" /><br /><sub><b>Report</b> a broken test by hand</sub></td>
  </tr>
</table>
<sub>All people, repositories and commits in the screenshots are made up.</sub>
</div>

<details>
<summary><b>More screens</b>: login, team settings, profile, and a whole case from top to bottom</summary>
<br />

| Login | Team settings | Profile |
|---|---|---|
| ![Login](docs/screenshots/login.png) | ![Team settings](docs/screenshots/team-settings.png) | ![Profile](docs/screenshots/profile.png) |

Every step of a case is saved and shown, so you can check how the system reached its answer:

<img src="docs/screenshots/case-detail-full.png" width="720" alt="All steps of one case" />

</details>

---

## 🔎 A real example

This is bug P01 from the [planted-bug project](#-results), a small library app used to test RegTrace.

**1. Someone pushes a change.** The commit message says "Give members one day of grace before fines":

```diff
 def calculate_fine(days_late: int, student: bool = False) -> float:
     settings = load_settings()
-    if days_late > 0:
+    if days_late > 1:
         fine = days_late * settings["fine_per_day"]
```

**2. A test that used to pass now fails**, maybe a few commits later:

```
FAILED tests/test_fines.py::test_fine_one_day_late - assert 0.0 == 0.5
```

**3. RegTrace works out what happened.** It runs the test again to be sure the failure is real, searches the commits with `git bisect`, and asks the local AI to explain the change. This took about 25 seconds.

**4. The author gets one Discord message:**

```
A test that used to pass now fails in sample-team/library-app
Guilty commit: 835d75d by @ali
Failing test: tests/test_fines.py::test_fine_one_day_late
Bug type: condition changed
Why: The change from if days_late > 0: to if days_late > 1: in the calculate_fine function
     causes the function to return 0.0 for days_late equal to 1, which is different from the expected 0.5.
Details: http://localhost:8000/cases/10
```

**5. The author pushes a fix.** RegTrace sees the test pass again and marks the case **Fixed** by itself.

---

## ✨ Features

| | Feature | Details |
|---|---|---|
| 👀 | **Watches GitHub** | Checks the branch you picked every 60 seconds and tests each new push |
| 🎲 | **Ignores flaky tests** | Runs the test 5 more times on the old and the new commit, so a random failure blames nobody |
| 📅 | **Spots environment changes** | If the old commit now fails too, the code is not the cause (for example a date has passed) |
| 🎯 | **Finds the guilty commit** | `git bisect`, then confirmed 3 out of 3 times on that commit and on the one before it |
| 🏷️ | **Names the bug type** | Code rules decide first. The AI only chooses when no rule fits |
| 🤖 | **Explains in plain English** | Qwen2.5-Coder 1.5B through Ollama, on your own machine. No cloud AI |
| ✅ | **Checks the AI's answer** | Made-up function names are rejected. "Verified" means undoing the blamed function made the test pass |
| 💬 | **Tells the right person** | One Discord message per case, mentioning only the author |
| 🔁 | **Closes cases by itself** | A case becomes Fixed when its test passes again |
| 🕰️ | **Loads past cases** | Tests the last 50 commits when you connect a repository |
| 📊 | **Dashboard** | Bug types, errors per week, average time to fix. "My errors" is only shown to you |

---

## 🧠 How it works

### Architecture

```mermaid
flowchart TB
    U["Student's browser"]
    GH[("GitHub repository")]
    DC["Discord channel"]

    subgraph HOST["Your computer"]
        WEB["<b>web</b><br/>FastAPI, 8 screens"]
        DB[("<b>db</b><br/>PostgreSQL")]
        WK["<b>worker</b><br/>watcher and pipeline"]
        SB["<b>sandbox containers</b><br/>pytest, no network"]
        OL["<b>Ollama</b><br/>Qwen2.5-Coder 1.5B"]
    end

    U <--> WEB
    WEB -- "adds jobs" --> DB
    DB -- "gives jobs" --> WK
    GH -- "read-only fetch" --> WK
    WK -- "runs tests" --> SB
    WK -- "sends evidence" --> OL
    WK -- "one message" --> DC
```

`web`, `db` and `worker` start together with Docker Compose. The worker starts a new sandbox container for each test run. The website also asks GitHub directly for sign-in and when you connect a repository.

The website never does slow work. It adds a job to the database, and the worker picks it up.

### What happens to a broken test

```mermaid
flowchart TD
    A["New push"] --> B["1. Run the tests offline"]
    B --> C{"Did a passing<br/>test start failing?"}
    C -- no --> Z["Nothing to do"]
    C -- yes --> D["2. Triage: run it again,<br/>5 times on each commit"]
    D -- "sometimes passes" --> E["Flaky: nobody blamed"]
    D -- "old commit fails too" --> F["Environment changed: nobody blamed"]
    D -- "real" --> G["3. git bisect finds the commit"]
    G --> H["4. Collect evidence:<br/>failure, call path, diff, functions, test"]
    H --> I["5. Code rules name the bug type"]
    I --> J["6. Local AI explains the cause"]
    J --> K["7. Check the answer,<br/>undo the change, run the test"]
    K --> L["8. Discord message to the author"]
    L --> M["Later push: test passes, case is Fixed"]
```

The guilty commit and its author always come from running the tests, **never from the AI**. If Ollama is off or its answer fails the checks, the case still opens with the facts only.

| Evidence level | What it means |
|---|---|
| **Verified** | Putting back the old lines of the blamed function makes the test pass |
| **Unverified** | The AI's answer passed the checks, but undoing the function did not prove it |
| **Facts only** | The AI's answer failed a check, so it is not shown |

### Database

Nine tables, drawn in [docs/ERD.md](docs/ERD.md).

---

## 📏 Results

RegTrace was tested on **library-app**, a small project built for this purpose with 12 planted failures: 10 real bugs, 1 flaky test and 1 environment change.

| Measure | Result |
|---|---|
| Real failures told apart from flaky and environment ones | **12 / 12** |
| Nobody blamed for a flaky or environment failure | **2 / 2** |
| Right guilty commit and author | **10 / 10** |
| Right bug type | **9 / 10** |
| Right function named by the AI | **9 / 10** |
| AI explanation fully right, judged by a person | **7 / 10** (2 partly right, 1 wrong) |
| Time from failing commit to explanation | about **24 s** (at most 26 s) |

The time leaves out the first test run, the wait for the next check of GitHub, and sending the message. The prompt was tuned on 5 of the 10 real bugs, so the AI numbers are a little generous. This is also a small test set: expect other projects to behave differently.

Details for each bug: [docs/RESULTS.md](docs/RESULTS.md) · What was planted: [docs/PLANTED_BUGS.md](docs/PLANTED_BUGS.md)

---

## 🛠 Tech stack

| Layer | Tools |
|---|---|
| Web | FastAPI, Jinja2, Bootstrap 5, Chart.js (both saved locally, so the screens need no CDN) |
| Data | PostgreSQL 16, SQLAlchemy 2, Alembic |
| Pipeline | Python 3.11, Docker, git, pytest |
| AI | Ollama with `qwen2.5-coder:1.5b` |
| Connections | GitHub App (read-only), Discord webhook |

---

## 🚀 Getting started

### 1. Install the tools

- [Docker Desktop](https://www.docker.com/products/docker-desktop) (on Windows it needs WSL 2, which the installer offers)
- [Git](https://git-scm.com)
- [Ollama](https://ollama.com), then download the model (about 1 GB):

```
ollama pull qwen2.5-coder:1.5b
```

Without Ollama everything else still works, but cases show facts only.

### 2. Get the code and make your settings file

```
git clone https://github.com/le-kLirk/regtrace.git
cd regtrace
```

Copy `.env.example` to a new file named `.env`, then set `SECRET_KEY` to a long random text. Every setting is explained in the file. Git ignores `.env`, so your keys stay on your computer.

### 3. Try it with sample data (no GitHub needed)

Set `DEV_LOGIN=true` in `.env`, then start everything:

```
docker compose up --build
```

The first start takes a few minutes. In a second terminal, add the sample data:

```
docker compose exec web python -m regtrace.seed
```

Open <http://localhost:8000/dev/login> and sign in as `ali` (team leader) or `mei` (member). The sample repository is not on GitHub, so its screens show a "not found on GitHub" notice.

> [!WARNING]
> With `DEV_LOGIN=true`, anyone who can open the website can sign in as any user without a password. Set it back to `false` before you use real repositories.

### 4. Create your GitHub App

RegTrace needs a GitHub App of your own for sign-in and for reading repositories.

1. On GitHub, open **Settings > Developer settings > GitHub Apps > New GitHub App**.
2. **Homepage URL:** `http://localhost:8000`
3. **Callback URL:** `http://localhost:8000/auth/github/callback`
4. **Webhook:** untick **Active**. RegTrace checks GitHub by itself, so it needs no webhook.
5. **Repository permissions:** set **Contents** to **Read-only**. **Metadata** is added for you. Leave the rest alone.
6. Create the app, then copy the **App ID** and **Client ID** into `.env`.
7. Click **Generate a new client secret** and copy it into `.env`.
8. Click **Generate a private key** and save the downloaded file as `secrets/github-app.pem`.
9. Open **Install App** and install it on the repository you want to watch.

| `.env` setting | Where it comes from |
|---|---|
| `GITHUB_APP_ID` | App ID on the app's page |
| `GITHUB_CLIENT_ID` | Client ID on the app's page |
| `GITHUB_CLIENT_SECRET` | The secret you generated |
| `GITHUB_APP_PRIVATE_KEY_PATH` | Leave as `./secrets/github-app.pem` |

Apply the new settings:

```
docker compose up -d --force-recreate web worker
```

### 5. Use it

1. Sign in with GitHub at <http://localhost:8000>.
2. **Connect repository:** enter `owner/name` and the branch to watch. You become the team leader, and people with commits on that branch become members.
3. **Profile:** each member adds the emails they commit with and their Discord user ID.
4. **Team settings:** the leader pastes a Discord webhook link and sends a test message.
5. Push a commit that breaks a test, and watch the case open.

The watched repository must use **pytest**. Its `requirements.txt` is installed before the tests run.

### Run the tests

```
pip install -r requirements.txt
python -m pytest
```

The tests use a temporary SQLite database. Those that need Docker or git are skipped when it is missing.

<details>
<summary><b>Useful settings</b></summary>
<br />

| Setting | Default | What it does |
|---|---|---|
| `POLL_SECONDS` | 60 | How often GitHub is checked |
| `FLAKY_RERUNS` | 5 | How many times a failing test is run again on each commit |
| `HISTORY_COMMITS` | 50 | How many past commits are tested when a repository is connected |
| `TEST_TIMEOUT` | 300 | Seconds before a test run is stopped |
| `CONTAINER_CPU`, `CONTAINER_MEM` | 1, 1g | Limits for each sandbox container |
| `MODEL_NAME` | qwen2.5-coder:1.5b | Any model your Ollama has. The results above are for this one only |

</details>

<details>
<summary><b>Rebuild the planted-bug project and score it again</b></summary>
<br />

```
python -m planted.build --check      build library-app next to this folder and prove every bug
python -m planted.score_bisect       triage and bisect every bug (needs Docker)
python -m planted.score_ai           explain every bug (needs Docker and Ollama)
python -m planted.results_sheet      write docs/RESULTS.md
```

</details>

<details>
<summary><b>Change a database table</b></summary>
<br />

Edit `regtrace/models.py`, then create a migration and check the new file in `migrations/versions/`:

```
docker compose exec web alembic revision --autogenerate -m "describe the change"
```

New migrations are applied each time the `web` container starts.

</details>

---

## 📁 Project structure

<details>
<summary><b>Show the folders</b></summary>

```
regtrace/
  config.py            settings from .env
  models.py            the 9 database tables
  states.py            case states, job states, bug types
  github_app.py        talking to GitHub, read-only
  secret_box.py        encrypts Discord webhook links
  watcher.py           checks GitHub for new pushes
  worker.py            takes jobs and runs the pipeline
  seed.py              sample data
  pipeline/
    runner.py          1. run tests offline in Docker
    triage.py          2. real, flaky or environment changed
    bisector.py        3. find the guilty commit
    context.py         4. collect evidence for the AI
    rules.py           5. bug-type rules
    explainer.py       6. local AI explanation
    verifier.py        7. check the AI's answer
    hunk_undo.py       7b. undo the change and run the test again
    notifier.py        8. Discord message
    fixer.py           close cases that are fixed
  web/                 routes, templates and styles for the 8 screens
migrations/            Alembic table changes
sandbox/               image the watched project's tests run in
prompts/               AI prompts (explain_v2.txt is in use)
planted/               builds and scores the planted-bug project
docs/                  ERD, results, screenshots
tests/                 automatic tests
```

</details>

---

## 🔒 Security and privacy

- **Tests run in a locked container:** no network, a non-admin user, a read-only system, and limits on CPU, memory, processes and time.
- **Your code goes to no cloud AI.** The model runs on your machine through Ollama. The Discord message does include the test name, commit and explanation.
- **GitHub access is read-only.** RegTrace cannot push to or change a repository.
- **Webhook links are encrypted** in the database with your `SECRET_KEY`, and never shown on screen.
- **AI and commit text is cleaned** before it reaches Discord, so it cannot mention people or add links.

Before you run it for other people, know that:

- Installing a project's `requirements.txt` is the one step **with** internet access. Only connect repositories you trust.
- The worker controls Docker on the host through `docker.sock`, which is close to full control of that computer.
- The database password in `docker-compose.yml` is a simple default, so port 5433 only accepts connections from your own computer. The website on port 8000 can still be opened by others on your network.
- It was built to run on one computer for one team, not as a public website.

---

## 🚧 Known limits

- Python projects that use pytest only.
- Only the branch you chose is watched. A bug on another branch is seen after it is merged.
- The small AI model can misread a change. Trust the guilty commit first and the explanation second.
- A flaky test can still look real by chance. For one that fails half the time, that is about 1 in 1000.
- Times are shown in Malaysia time (UTC+8).

---

<div align="center">

Built as a five-person university project.
No open-source licence has been chosen yet, so please ask before reusing the code.

</div>
