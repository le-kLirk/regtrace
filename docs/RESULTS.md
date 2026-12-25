# Results on the planted bugs

Made by `python -m planted.results_sheet` from the triage and bisect results (docs/BISECT_RESULTS.md) and the AI results (docs/AI_RESULTS.md). What each bug is: docs/PLANTED_BUGS.md.
12 planted bugs in library-app: 10 real bugs, P11 flaky, P12 env drift.

## What a student gets

| Measure | Result | Comes from |
| --- | --- | --- |
| Real failures told apart from flaky and environment ones | 12/12 | triage |
| Nobody blamed for a flaky or environment failure | 2/2 | triage |
| Right guilty commit and author, confirmed 3/3 | 10/10 | bisector |
| Right bug type on the case | 9/10 | rules, then AI |
| Right function named | 9/10 | AI |
| AI answer shown (passed the verifier) | 10/10 | verifier |
| Explanation fully right (judged by a person) | 7/10 (partly 2, wrong 1) | AI (prompt explain_v2) |
| Time from the failing commit to the explanation | about 24 s (at most 26 s) | triage, bisect and AI added up |

The time does not include the first test run that finds the failure, waiting for the next poll (up to 60 s) or sending the Discord message.

## Each bug

| Bug | Expected | Triage | Guilty commit and author | Bug type on case | Function | Explanation | Triage and bisect s | AI s | What the bug is |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P01 | REAL | yes | yes | condition_changed (right) | yes | yes | 23 | 2 | calculate_fine() changed days_late > 0 to days_late > 1, so a book returned 1 day late is no longer fined. |
| P02 | REAL | yes | yes | off_by_one (right) | yes | partly | 19 | 3 | top_borrowers() became a loop over range(1, n), which skips the first name and gives one name too few. |
| P03 | REAL | yes | yes | none_check_removed (right) | yes | yes | 18 | 4 | title_of() no longer checks for a missing book, so an unknown ISBN raises AttributeError instead of giving 'Unknown book'. |
| P04 | REAL | yes | yes | wrong_calculation (right) | yes | yes | 19 | 2 | The student discount is taken off as RM0.20 instead of 20 percent, so a RM2.00 fine becomes RM1.80 instead of RM1.60. A later commit in the range cannot be installed (typo in requirements.txt), so the bisector must skip it. |
| P05 | REAL | yes | yes | signature_mismatch (right) | yes | yes | 20 | 2 | borrow() got a new required parameter loan_days, so every call with three arguments now raises TypeError. |
| P06 | REAL | yes | yes | return_value_changed (right) | yes | yes | 24 | 2 | return_book() now returns the Loan object instead of the fine, so callers that expect a number get the wrong value. |
| P07 | REAL | yes | yes | error_handling_changed (right) | yes | yes | 24 | 2 | borrow() now prints a message and returns None for a book that is already on loan, instead of raising ValueError. |
| P08 | REAL | yes | yes | dependency_config (right) | **no** | yes | 23 | 2 | settings.json lowers max_loans from 5 to 3. No Python code changed, but a member can no longer borrow 5 books. |
| P09 | REAL | yes | yes | condition_changed (**wrong**) | yes | no | 22 | 2 | search() now also looks at the author, but the title check lost .lower(), so searching 'python' no longer finds 'Learning Python'. |
| P10 | REAL | yes | yes | condition_changed (right) | yes | partly | 22 | 2 | card_is_valid() changed today <= card_expires to today < card_expires, so a card is refused on its last day. The same commit also adds days_left(), which is fine. |
| P11 | FLAKY | yes | nobody blamed | - | - | - | 13 | - | recommend() picks a random available book, but the test expects one particular book, so it passes about half the time on any commit. Nobody should be blamed. |
| P12 | ENV_DRIFT | yes | nobody blamed | - | - | - | 14 | - | The test checks a card that expires on 30 Nov 2026 against today's date. It passed when it was written and fails on every commit after that day. Nobody should be blamed. |

## What the numbers mean

- The facts are always right on these bugs: triage, the guilty commit and its author come from really running the tests, never from the AI.
- The AI explanation is the weak part. The small local model (1.5B) is right or partly right in most cases, but it can misread a change (P09) or add a detail that is not true (P10). The verifier only catches made-up names and bad format, so explanations are marked "unverified".
- Bug type: the rules alone get 9/10 right. When no rule fits (P09), the AI chooses, and there it chose wrong.
- The prompt was tuned on 5 dev bugs only (P01, P03, P05, P06, P09). On the other 5 the explanation score did not change, so the numbers above include some tuning on the dev bugs.
- P08 counts as a wrong function only because the answer sheet says can_borrow() and the AI says borrow(), the function that raises the error. A settings-only change has no single guilty function, so both are fair.
- P04 has a commit that cannot be installed, but the bisector's search never landed on it, so it did not need to skip it in this run. Skipping is covered by the automatic tests.
- P11 is random by design: with 5 reruns each side, about 1 run in 1000 could still call it REAL.
