"""Five evidence bundles made by hand from the planted bugs, in the shape the Context Builder makes.

Used to check that the prompt gives valid JSON. Each case also says the right bug type and function,
so we can see how good the answers are (the scores are in docs/AI_RESULTS.md, not tested).
"""
from regtrace.pipeline.types import Bundle

CASES = [
    {
        "id": "P01",
        "rule_type": "condition_changed",
        "bug_type": "condition_changed",
        "function": "calculate_fine",
        "bundle": Bundle(
            names={"calculate_fine", "test_fine_one_day_late", "library/fines.py", "tests/test_fines.py"},
            parts={
                "failure": "tests/test_fines.py::test_fine_one_day_late\n"
                           "AssertionError: assert 0.0 == 0.5\n +  where 0.0 = calculate_fine(1)",
                "call_path": "tests/test_fines.py:9 in test_fine_one_day_late",
                "diff": """--- a/library/fines.py
+++ b/library/fines.py
@@ -7,7 +7,7 @@ STUDENT_DISCOUNT = 0.2  # students pay 20% less
 def calculate_fine(days_late: int, student: bool = False) -> float:
     \"\"\"Fine in RM for a book returned `days_late` days after it was due.\"\"\"
     settings = load_settings()
-    if days_late > 0:
+    if days_late > 1:
         fine = days_late * settings["fine_per_day"]
     else:
         fine = 0.0""",
                "test": "def test_fine_one_day_late():\n    assert calculate_fine(1) == 0.5",
            },
        ),
    },
    {
        "id": "P03",
        "rule_type": "none_check_removed",
        "bug_type": "none_check_removed",
        "function": "title_of",
        "bundle": Bundle(
            names={"title_of", "find", "Catalogue", "test_title_of_missing_book", "library/books.py",
                   "tests/test_books.py"},
            parts={
                "failure": "tests/test_books.py::test_title_of_missing_book\n"
                           "AttributeError: 'NoneType' object has no attribute 'title'",
                "call_path": "tests/test_books.py:20 in test_title_of_missing_book\n"
                             "library/books.py:30 in title_of",
                "diff": """--- a/library/books.py
+++ b/library/books.py
@@ -27,10 +27,7 @@ class Catalogue:
         return None

     def title_of(self, isbn: str) -> str:
-        book = self.find(isbn)
-        if book is None:
-            return "Unknown book"
-        return book.title
+        return self.find(isbn).title""",
                "test": 'def test_title_of_missing_book(catalogue):\n    assert catalogue.title_of("999") == "Unknown book"',
            },
        ),
    },
    {
        "id": "P05",
        "rule_type": "signature_mismatch",
        "bug_type": "signature_mismatch",
        "function": "borrow",
        "bundle": Bundle(
            names={"borrow", "load_settings", "test_borrow_sets_due_date", "library/loans.py", "tests/test_loans.py"},
            parts={
                "failure": "tests/test_loans.py::test_borrow_sets_due_date\n"
                           "TypeError: borrow() missing 1 required positional argument: 'loan_days'",
                "call_path": "tests/test_loans.py:13 in test_borrow_sets_due_date",
                "diff": """--- a/library/loans.py
+++ b/library/loans.py
@@ -17,13 +17,12 @@ class Loan:
-def borrow(member: Member, book: Book, today: date) -> Loan:
+def borrow(member: Member, book: Book, today: date, loan_days: int) -> Loan:
     \"\"\"Lends a book to a member for the number of days in settings.json.\"\"\"
     if book.on_loan:
         raise ValueError(f"{book.title} is already on loan")
     if not member.can_borrow(today):
         raise ValueError(f"{member.name} cannot borrow more books")
-    loan_days = load_settings()["loan_days"]
     loan = Loan(book, member, today, today + timedelta(days=loan_days))""",
                "test": "def test_borrow_sets_due_date(catalogue, member):\n"
                        '    loan = borrow(member, catalogue.find("111"), TODAY)\n'
                        "    assert loan.due_on == date(2026, 11, 16)",
            },
        ),
    },
    {
        "id": "P06",
        "rule_type": "return_value_changed",
        "bug_type": "return_value_changed",
        "function": "return_book",
        "bundle": Bundle(
            names={"return_book", "calculate_fine", "days_late", "borrow", "test_return_late_book_gives_fine",
                   "library/loans.py", "tests/test_loans.py"},
            parts={
                "failure": "tests/test_loans.py::test_return_late_book_gives_fine\n"
                           "AssertionError: assert Loan(book=Book(isbn='222', title='Clean Code'), ...) == 1.5",
                "call_path": "tests/test_loans.py:45 in test_return_late_book_gives_fine",
                "diff": """--- a/library/loans.py
+++ b/library/loans.py
@@ -35,9 +35,10 @@ def days_late(loan: Loan, returned_on: date) -> int:
-def return_book(loan: Loan, returned_on: date) -> float:
-    \"\"\"Marks the book as returned and gives the fine to pay.\"\"\"
+def return_book(loan: Loan, returned_on: date) -> Loan:
+    \"\"\"Marks the book as returned and gives back the loan for the receipt screen.\"\"\"
     loan.returned_on = returned_on
     loan.book.on_loan = False
     loan.member.loans.remove(loan)
-    return calculate_fine(days_late(loan, returned_on))
+    loan.fine = calculate_fine(days_late(loan, returned_on))
+    return loan""",
                "test": "def test_return_late_book_gives_fine(catalogue, member):\n"
                        '    loan = borrow(member, catalogue.find("222"), TODAY)\n'
                        "    assert return_book(loan, date(2026, 11, 19)) == 1.5",
            },
        ),
    },
    {
        "id": "P09",
        "rule_type": "unknown",  # no rule matches: the AI must choose
        "bug_type": "other",
        "function": "search",
        "bundle": Bundle(
            names={"search", "Catalogue", "test_search_ignores_capitals", "library/books.py", "tests/test_books.py"},
            parts={
                "failure": "tests/test_books.py::test_search_ignores_capitals\n"
                           "AssertionError: assert [] == ['Learning Python']",
                "call_path": "tests/test_books.py:24 in test_search_ignores_capitals",
                "diff": """--- a/library/books.py
+++ b/library/books.py
@@ -33,9 +33,9 @@ class Catalogue:
     def search(self, text: str) -> list[Book]:
-        \"\"\"Books whose title contains the text, ignoring capitals.\"\"\"
+        \"\"\"Books whose title or author contains the text, ignoring capitals.\"\"\"
         text = text.lower()
-        return [book for book in self.books if text in book.title.lower()]
+        return [book for book in self.books if text in book.title or text in book.author.lower()]""",
                "test": "def test_search_ignores_capitals(catalogue):\n"
                        '    assert [book.title for book in catalogue.search("python")] == ["Learning Python"]',
            },
        ),
    },
]
