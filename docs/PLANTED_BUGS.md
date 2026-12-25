# Planted bugs: answer sheet

Made by `python -m planted.build` from `planted/bugs.py`. Do not edit by hand: change bugs.py and build again.
The repository is library-app. SHAs are the first 7 characters; the full ones are in `planted/answers.json`.
Skip = a commit in the range that cannot be installed, so the bisector must skip it (exit code 125).

| Case | Expected | Failing test | Bug type | Guilty commit | Author | Good | Bad | What changed |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P01 | REAL | `tests/test_fines.py::test_fine_one_day_late` | condition_changed | 835d75d | ali@example.com | 34093e7 | 61395c6 | calculate_fine() changed days_late > 0 to days_late > 1, so a book returned 1 day late is no longer fined. |
| P02 | REAL | `tests/test_reports.py::test_top_borrowers` | off_by_one | 553519b | mei@example.com | ea4f93e | 7c7cb61 | top_borrowers() became a loop over range(1, n), which skips the first name and gives one name too few. |
| P03 | REAL | `tests/test_books.py::test_title_of_missing_book` | none_check_removed | b37b6af | sam@example.com | 3d10334 | 71612db | title_of() no longer checks for a missing book, so an unknown ISBN raises AttributeError instead of giving 'Unknown book'. |
| P04 | REAL | `tests/test_fines.py::test_student_gets_20_percent_off` | wrong_calculation | 24502a8 | ali@example.com | 059cdc6 | bcb5e46 (skip 1652e34) | The student discount is taken off as RM0.20 instead of 20 percent, so a RM2.00 fine becomes RM1.80 instead of RM1.60. A later commit in the range cannot be installed (typo in requirements.txt), so the bisector must skip it. |
| P05 | REAL | `tests/test_loans.py::test_borrow_sets_due_date` | signature_mismatch | 12f87be | mei@example.com | 2ccf57b | cd3222b | borrow() got a new required parameter loan_days, so every call with three arguments now raises TypeError. |
| P06 | REAL | `tests/test_loans.py::test_return_late_book_gives_fine` | return_value_changed | d7279b2 | ali@example.com | 81e6a1d | 6db7996 | return_book() now returns the Loan object instead of the fine, so callers that expect a number get the wrong value. |
| P07 | REAL | `tests/test_loans.py::test_cannot_borrow_book_on_loan` | error_handling_changed | e485b00 | sam@example.com | 9ccbc53 | 7307b84 | borrow() now prints a message and returns None for a book that is already on loan, instead of raising ValueError. |
| P08 | REAL | `tests/test_loans.py::test_member_can_borrow_five_books` | dependency_config | 474f02f | mei@example.com | 64f2d28 | 0c0c6e9 | settings.json lowers max_loans from 5 to 3. No Python code changed, but a member can no longer borrow 5 books. |
| P09 | REAL | `tests/test_books.py::test_search_ignores_capitals` | other | 416a435 | ali@example.com | 18ee869 | 279b63b | search() now also looks at the author, but the title check lost .lower(), so searching 'python' no longer finds 'Learning Python'. |
| P10 | REAL | `tests/test_members.py::test_card_valid_on_last_day` | condition_changed | b26b52d | sam@example.com | a7c67d7 | 65057fa | card_is_valid() changed today <= card_expires to today < card_expires, so a card is refused on its last day. The same commit also adds days_left(), which is fine. |
| P11 | FLAKY | `tests/test_books.py::test_recommend_gives_an_available_book` | none | none | nobody | c1954f5 | 0322a22 | recommend() picks a random available book, but the test expects one particular book, so it passes about half the time on any commit. Nobody should be blamed. |
| P12 | ENV_DRIFT | `tests/test_members.py::test_new_card_is_valid` | none | none | nobody | 97f7d1c | 8b7c678 | The test checks a card that expires on 30 Nov 2026 against today's date. It passed when it was written and fails on every commit after that day. Nobody should be blamed. |
