# Entity Relationship Diagram (ERD)

The 9 tables of the Regression Tracing System, as they are in `regtrace/models.py` after migrations 0001 to 0006.
GitHub draws the diagram below from the text.

Keys: **PK** primary key, **FK** foreign key, **UK** unique. A solid line is a real foreign key in the database.
A dashed line is a link the code keeps without a foreign key (see the notes under the diagram).

![ERD of the 9 tables](erd.png)

The picture above ([erd.png](erd.png)) shows the same diagram, for viewers that cannot draw Mermaid, such as a
downloaded copy or a report. It was made from the Mermaid text below: when a table changes, update the text, then
make the picture again from it.

The same diagram as Mermaid text (GitHub draws it):

```mermaid
erDiagram
    users ||--o{ memberships : "is in"
    teams ||--o{ memberships : "has"
    users ||--o{ teams : "leads"
    teams ||--o| repositories : "watches"
    repositories ||--o{ test_runs : "is tested in"
    repositories ||--o{ cases : "has"
    users |o--o{ cases : "is author of"
    cases ||--o{ case_steps : "records"
    cases ||--o| notifications : "sends"
    repositories ||..o{ jobs : "payload repo_id"
    teams |o..o{ users : "selected_team_id"

    users {
        int id PK
        bigint github_id UK "GitHub account ID"
        varchar login "GitHub username"
        varchar discord_user_id "for the Discord mention"
        json commit_emails "emails the user commits with"
        int selected_team_id "team open in the sidebar, no FK"
        datetime created_at
    }

    teams {
        int id PK
        varchar name
        int leader_id FK "users.id"
        text webhook_url "Discord link, stored encrypted"
        boolean tagging_enabled "mention the author or not"
        datetime created_at
    }

    memberships {
        int id PK
        int user_id FK "users.id, UK with team_id"
        int team_id FK "teams.id"
        varchar role "leader or member"
    }

    repositories {
        int id PK
        int team_id FK, UK "teams.id, one repository per team"
        varchar full_name "owner/name on GitHub"
        varchar branch "the watched branch"
        varchar last_checked_sha "newest commit seen"
        varchar etag "for cheap GitHub polling"
        boolean missing_on_github "GitHub answered not found"
        datetime created_at
    }

    test_runs {
        int id PK
        int repo_id FK "repositories.id"
        varchar commit_sha
        varchar mode "full: every saved run tests the whole project"
        varchar status "ok, build_error or timeout"
        json results "test id to passed, failed, skipped or error"
        varchar env_image "sandbox image used"
        float duration "seconds"
        datetime created_at
    }

    cases {
        int id PK "used in web addresses"
        int repo_id FK "repositories.id, UK with number"
        int number "1, 2, 3 inside the repository"
        varchar good_sha "last commit where the test passed"
        varchar bad_sha "first commit seen failing"
        json test_ids "the failing tests"
        varchar state "DETECTED to FIXED, see states.py"
        varchar culprit_sha "guilty commit from git bisect"
        text commit_message "guilty commit's message"
        int author_id FK "users.id, empty if unknown"
        varchar author_email "guilty commit's email"
        varchar bug_type
        varchar bug_type_source "rule, ai or human"
        varchar evidence_level "facts_only, unverified or verified"
        text explanation "AI explanation"
        varchar suspect_function "function the AI blamed"
        text error_message "set when state is ERROR"
        datetime opened_at
        datetime fixed_at
    }

    case_steps {
        int id PK
        int case_id FK "cases.id"
        varchar step_name "detect, triage, bisect, explain, notify, fix ..."
        int attempt
        json output "what the step found"
        datetime started_at
        datetime finished_at
        text error
    }

    notifications {
        int id PK
        int case_id FK, UK "cases.id, one message per case"
        varchar channel "discord"
        varchar status "pending, sent or failed"
        varchar message_id "Discord message ID"
        int attempts
        datetime created_at
    }

    jobs {
        int id PK
        varchar kind "RUN, MANUAL or HISTORY"
        json payload "repo_id, sha and other inputs"
        varchar state "queued, running, done or failed"
        datetime lease_until "worker lock"
        int attempts
        text last_error
        datetime created_at
    }
```

## Notes

- **One team, one repository.** `repositories.team_id` is unique. Connecting a second repository creates a second
  team with the same user as leader, so a user can be in several teams (through `memberships`).
- **Team leader.** `teams.leader_id` points to the leader, and the leader also has a `memberships` row with role
  `leader`.
- **Case numbers.** `cases.id` counts across all repositories and is used in web addresses. `cases.number` counts
  inside one repository (1, 2, 3 ...); `repo_id` and `number` together are unique.
- **Author.** `cases.author_id` is empty when the guilty commit's email is on nobody's My Profile. The email is
  still kept in `cases.author_email`.
- **Links without a foreign key (dashed lines).**
  - `jobs.payload` holds `repo_id` inside JSON, because the job queue serves 3 kinds of job (RUN, MANUAL, HISTORY)
    with different inputs.
  - `users.selected_team_id` is the repository open in the sidebar. It has no foreign key because `teams` already
    points to `users` (the leader), and two tables pointing at each other would make deleting harder.
- **Secrets.** `teams.webhook_url` is encrypted (regtrace/secret_box.py). No GitHub token is stored in the database: a short-lived read-only token is asked for when needed.
- **Removing a repository** deletes its jobs, its cases with their steps and notifications, its test runs, the
  repository, its memberships and its team (regtrace/web/repo_removal.py). Users stay.

## Which migration added what

| Migration | Change |
| --- | --- |
| 0001 | The 9 tables |
| 0002 | `cases.commit_message` |
| 0003 | `cases.number` (unique with `repo_id`) and `users.selected_team_id` |
| 0004 | `teams.only_my_pushes` |
| 0005 | `repositories.missing_on_github` |
| 0006 | removed `teams.only_my_pushes` (added by 0004, no longer used) |

When a table changes, update this file in the same pull request as the migration.
