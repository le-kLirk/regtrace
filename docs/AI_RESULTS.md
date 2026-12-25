# AI results on the planted bugs

Made by `python -m planted.score_ai` on 08 Dec 2026. Model qwen2.5-coder:1.5b, prompt explain_v2, temperature 0, seed 42.
Only the real bugs are here: the flaky (P11) and environment (P12) cases never reach the AI.
Dev set (the prompt may be tuned on these): P01, P03, P05, P06, P09. The rest is the test set.

## Summary

| Measure | Result |
| --- | --- |
| Usable answer (valid JSON, no made-up names) | 10/10 |
| Answered on the first try | 9/10 |
| Right suspect function | 9/10 |
| Right bug type from the rules alone | 9/10 |
| Right bug type from the AI alone | 9/10 |
| Right bug type on the case (rule first, then AI) | 9/10 |
| Explanation right (judged by a person) | 7/10 |
| Slowest explain step | 3.7 s |

## Each bug

| Bug | Set | Expected type | Rule | AI | Case gets | Type right | Function (AI) | Function right | Usable | Tries | Seconds | Tokens | Explanation right? |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P01 | dev | condition_changed | condition_changed | condition_changed | condition_changed | yes | calculate_fine | yes | yes | 1 | 2.2 | 1359 | yes: a 1-day-late book now gets 0.0 instead of 0.5 |
| P02 | test | off_by_one | off_by_one | off_by_one | off_by_one | yes | top_borrowers | yes | yes | 1 | 2.9 | 1379 | partly: expected and got are right, but the cause is muddled (does not say range(1, n) skips the first name) |
| P03 | dev | none_check_removed | none_check_removed | none_check_removed | none_check_removed | yes | Catalogue.title_of | yes | yes | 2 | 3.7 | 1312 | yes: AttributeError because .title is read from None (says 'returned None', a small slip) |
| P04 | test | wrong_calculation | wrong_calculation | wrong_calculation | wrong_calculation | yes | calculate_fine | yes | yes | 1 | 1.9 | 1348 | yes: subtracts the discount instead of multiplying by (1 - discount) |
| P05 | dev | signature_mismatch | signature_mismatch | signature_mismatch | signature_mismatch | yes | borrow | yes | yes | 1 | 1.9 | 1706 | yes: new required loan_days, so the old call raises TypeError |
| P06 | dev | return_value_changed | return_value_changed | return_value_changed | return_value_changed | yes | return_book | yes | yes | 1 | 1.8 | 1661 | yes: returns a Loan instead of the fine |
| P07 | test | error_handling_changed | error_handling_changed | error_handling_changed | error_handling_changed | yes | borrow | yes | yes | 1 | 2.1 | 1701 | yes: prints a message instead of raising ValueError |
| P08 | test | dependency_config | dependency_config | dependency_config | dependency_config | yes | borrow | **no** | yes | 1 | 1.6 | 1103 | yes: max_loans 5 to 3 in settings.json, so borrow raises ValueError on the 4th book |
| P09 | dev | other | unknown | condition_changed | condition_changed | **no** | Catalogue.search | yes | yes | 1 | 2.0 | 1477 | no: misses that the title check lost .lower(); 'does not check the author's title' is wrong |
| P10 | test | condition_changed | condition_changed | condition_changed | condition_changed | yes | Member.card_is_valid | yes | yes | 1 | 2.2 | 1567 | partly: right change, but 'last day of the month' is made up (it is the card's expiry day) |

## The explanations students would see

**P01** (calculate_fine, condition_changed).

> The change from `if days_late > 0:` to `if days_late > 1:` in the `calculate_fine` function causes the function to return 0.0 for `days_late` equal to 1, which is different from the expected 0.5.

**P02** (top_borrowers, off_by_one).

> The test expected ['Aisyah', 'Ben'] but got ['Ben'] because the function `top_borrowers` is returning the top `n` elements instead of the top `n-1` elements. The change in the function is that it is now returning the top `n` elements instead of the top `n-1` elements. This is causing the test to fail because it is expecting the top `n` elements but is getting the top `n-1` elements.

**P03** (title_of, none_check_removed).

> The test expected 'Unknown book' but the code returned None. This is because the `find` method did not return a book when the ISBN was not found, and the `title` method was called on None, which raises an AttributeError.

**P04** (calculate_fine, wrong_calculation).

> The function `calculate_fine` subtracts `STUDENT_DISCOUNT` from the fine instead of multiplying it by `(1 - STUDENT_DISCOUNT)`. This change causes the fine to be calculated incorrectly.

**P05** (borrow, signature_mismatch).

> The function `borrow` now takes an additional argument `loan_days`, which was not present in the previous version. This change causes the function to raise a `TypeError` because it expects `loan_days` to be provided when calling the function.

**P06** (return_book, return_value_changed).

> The function `return_book` now returns a `Loan` object instead of a float. This change affects the test because it expects a float value but receives a `Loan` object. The test fails because it tries to compare a `Loan` object with a float, which is not allowed.

**P07** (borrow, error_handling_changed).

> The change in the `borrow` function from raising a `ValueError` to printing a message and returning `None` makes the code behave differently. When the book is already on loan, the function now prints a message instead of raising an error, which causes the test to fail.

**P08** (can_borrow, dependency_config).

> The change in the `max_loans` setting from 5 to 3 in the `settings.json` file causes the `borrow` function to raise a `ValueError` when trying to borrow more books than the maximum allowed.

**P09** (search, other).

> The change in the `search` method from `text in book.title.lower()` to `text in book.title or text in book.author.lower()` makes the code give the wrong result. The test expects a list containing 'Learning Python', but the code returns an empty list because it does not check the author's title.

**P10** (card_is_valid, condition_changed).

> The change in the `card_is_valid` method from `today <= self.card_expires` to `today < self.card_expires` makes the code return `False` when the card expires on the last day of the month. This is because the `<=` operator is inclusive, meaning it includes the last day of the month, while the `<` operator is exclusive, meaning it does not include the last day of the month. This change in the comparison logic causes the test to fail.

## Notes

- Prompt v1 on the same evidence: explanation right 4/10 (P04, P06, P07, P08); P01, P02, P03, P05, P10 partly; P09 no. Prompt v2 gives 7/10.
- The gain is on the dev set (1/5 right with v1, 4/5 with v2), where the prompt was tuned. On the test set both versions get 3/5 (P04, P07, P08), and v2 made no explanation worse.
- Two variants were tried and dropped: a longer rule about errors made P01 worse ('always returns 0.0').
- The same prompt twice can give slightly different wording (P06, P07, P09 changed between runs) even at temperature 0 with a fixed seed, probably from the GPU. Whether each answer was right did not change.
- P09 is the hard case in every version: the rules say unknown and the AI says condition_changed (the answer sheet says other). The verifier cannot catch wrong reasoning, only made-up names and bad format.
- P08: the answer sheet names can_borrow, the AI names borrow, the function that raises the error in the call path. For a settings-only change both are fair, but the strict score counts it wrong.
- Every answer is 'unverified' because the 'verified' level needs hunk-undo, which these scoring runs did not use.

