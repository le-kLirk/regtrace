"""Planted-bug project: the library app and the bugs planted in it.

build.py turns this file into a real git repository called library-app, one commit at a time.
Because we planted every bug ourselves, we know the right answer for each one (answers.json).

The history has 12 cases, each made of a few commits:
  REAL       good commit, normal commits, the GUILTY commit, normal commits, bad commit, then a fix
  FLAKY      a test that passes or fails by chance; nobody should be blamed
  ENV_DRIFT  a test that depends on today's date; it now fails on every commit, so nobody is blamed

A commit is a list of changes. A change is one of:
  write(path, text)       create or replace a whole file
  edit(path, old, new)    replace text that appears exactly once in the file
  append(path, text)      add text to the end of the file
"""

ALI = ("Ali", "ali@example.com")      # same emails as the sample users in regtrace/seed.py
MEI = ("Mei", "mei@example.com")
SAM = ("Sam", "sam@example.com")      # not a user of the system: the case is found but nobody is mentioned


def write(path, text):
    return ("write", path, text)


def edit(path, old, new):
    return ("edit", path, old, new)


def append(path, text):
    return ("append", path, text)


def commit(author, message, *changes, breaks_build=False):
    return {"author": author, "message": message, "changes": list(changes), "breaks_build": breaks_build}


def log(author, line):
    """A small commit that only adds a line to the changelog."""
    return commit(author, "Update changelog", append("CHANGELOG.md", f"- {line}\n"))


def undo(author, message, bug):
    """A fix commit that puts back exactly what the guilty commit changed."""
    return commit(author, message, *[edit(path, new, old) for _, path, old, new in bug["changes"]])


# ---------------------------------------------------------------------------------------------
# The first commit: a small library app with passing tests
# ---------------------------------------------------------------------------------------------

BASE = {
    "README.md": '''# Library App

A small library system: books, members, loans and late fines.

Run the tests:

    pip install -r requirements.txt
    python -m pytest
''',
    "requirements.txt": "pytest>=8\n",
    "pytest.ini": "[pytest]\npythonpath = .\ntestpaths = tests\n",
    ".gitignore": "__pycache__/\n.pytest_cache/\n.venv/\n",
    "library/__init__.py": '"""Library app: books, members, loans and fines."""\n',
    "library/settings.json": '''{
  "loan_days": 14,
  "max_loans": 5,
  "fine_per_day": 0.5,
  "max_fine": 10.0
}
''',
    "library/settings.py": '''"""Reads the library settings from settings.json."""
import json
from pathlib import Path

SETTINGS_FILE = Path(__file__).with_name("settings.json")


def load_settings() -> dict:
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
''',
    "library/books.py": '''"""Books and the catalogue."""
from dataclasses import dataclass, field


@dataclass
class Book:
    isbn: str
    title: str
    author: str
    tags: list[str] = field(default_factory=list)
    on_loan: bool = False


class Catalogue:
    def __init__(self):
        self.books: list[Book] = []

    def add(self, book: Book) -> None:
        if self.find(book.isbn) is not None:
            raise ValueError(f"ISBN {book.isbn} is already in the catalogue")
        self.books.append(book)

    def find(self, isbn: str) -> Book | None:
        for book in self.books:
            if book.isbn == isbn:
                return book
        return None

    def title_of(self, isbn: str) -> str:
        book = self.find(isbn)
        if book is None:
            return "Unknown book"
        return book.title

    def search(self, text: str) -> list[Book]:
        """Books whose title contains the text, ignoring capitals."""
        text = text.lower()
        return [book for book in self.books if text in book.title.lower()]

    def available(self) -> list[Book]:
        return [book for book in self.books if not book.on_loan]
''',
    "library/members.py": '''"""Library members and their cards."""
from dataclasses import dataclass, field
from datetime import date

from library.settings import load_settings


@dataclass
class Member:
    member_id: str
    name: str
    card_expires: date
    loans: list = field(default_factory=list)

    def card_is_valid(self, today: date) -> bool:
        return today <= self.card_expires

    def can_borrow(self, today: date) -> bool:
        max_loans = load_settings()["max_loans"]
        return self.card_is_valid(today) and len(self.loans) < max_loans
''',
    "library/fines.py": '''"""Late fines."""
from library.settings import load_settings

STUDENT_DISCOUNT = 0.2  # students pay 20% less


def calculate_fine(days_late: int, student: bool = False) -> float:
    """Fine in RM for a book returned `days_late` days after it was due."""
    settings = load_settings()
    if days_late > 0:
        fine = days_late * settings["fine_per_day"]
    else:
        fine = 0.0
    if student:
        fine = fine * (1 - STUDENT_DISCOUNT)
    return round(min(fine, settings["max_fine"]), 2)
''',
    "library/loans.py": '''"""Borrowing and returning books."""
from dataclasses import dataclass
from datetime import date, timedelta

from library.books import Book
from library.fines import calculate_fine
from library.members import Member
from library.settings import load_settings


@dataclass(eq=False)
class Loan:
    book: Book
    member: Member
    borrowed_on: date
    due_on: date
    returned_on: date | None = None


def borrow(member: Member, book: Book, today: date) -> Loan:
    """Lends a book to a member for the number of days in settings.json."""
    if book.on_loan:
        raise ValueError(f"{book.title} is already on loan")
    if not member.can_borrow(today):
        raise ValueError(f"{member.name} cannot borrow more books")
    loan_days = load_settings()["loan_days"]
    loan = Loan(book, member, today, today + timedelta(days=loan_days))
    book.on_loan = True
    member.loans.append(loan)
    return loan


def days_late(loan: Loan, returned_on: date) -> int:
    return max(0, (returned_on - loan.due_on).days)


def return_book(loan: Loan, returned_on: date) -> float:
    """Marks the book as returned and gives the fine to pay."""
    loan.returned_on = returned_on
    loan.book.on_loan = False
    loan.member.loans.remove(loan)
    return calculate_fine(days_late(loan, returned_on))
''',
    "library/reports.py": '''"""Reports for the librarian."""
from datetime import date


def overdue_loans(loans: list, today: date) -> list:
    """Loans not returned that are past their due date, oldest first."""
    late = [loan for loan in loans if loan.returned_on is None and loan.due_on < today]
    return sorted(late, key=lambda loan: loan.due_on)


def top_borrowers(loans: list, n: int = 3) -> list[str]:
    """Names of the members with the most loans, most first."""
    counts = {}
    for loan in loans:
        counts[loan.member.name] = counts.get(loan.member.name, 0) + 1
    ranked = sorted(counts, key=lambda name: (-counts[name], name))
    return ranked[:n]
''',
    "tests/conftest.py": '''from datetime import date

import pytest

from library.books import Book, Catalogue
from library.members import Member


@pytest.fixture
def catalogue():
    cat = Catalogue()
    cat.add(Book("111", "Learning Python", "Mark Lutz"))
    cat.add(Book("222", "Clean Code", "Robert Martin"))
    cat.add(Book("333", "The Pragmatic Programmer", "Andy Hunt"))
    return cat


@pytest.fixture
def member():
    return Member("M1", "Aisyah", card_expires=date(2027, 6, 30))
''',
    "tests/test_books.py": '''import pytest

from library.books import Book


def test_add_and_find(catalogue):
    assert catalogue.find("222").title == "Clean Code"


def test_cannot_add_same_isbn_twice(catalogue):
    with pytest.raises(ValueError):
        catalogue.add(Book("111", "Another Book", "Someone"))


def test_title_of_known_book(catalogue):
    assert catalogue.title_of("333") == "The Pragmatic Programmer"


def test_title_of_missing_book(catalogue):
    assert catalogue.title_of("999") == "Unknown book"


def test_search_ignores_capitals(catalogue):
    assert [book.title for book in catalogue.search("python")] == ["Learning Python"]


def test_available_skips_books_on_loan(catalogue):
    catalogue.find("111").on_loan = True
    assert [book.isbn for book in catalogue.available()] == ["222", "333"]
''',
    "tests/test_members.py": '''from datetime import date

from library.members import Member

TODAY = date(2026, 11, 2)


def test_card_valid_before_expiry(member):
    assert member.card_is_valid(TODAY)


def test_card_valid_on_last_day():
    assert Member("M2", "Ben", card_expires=TODAY).card_is_valid(TODAY)


def test_card_expired():
    assert not Member("M3", "Chong", card_expires=date(2026, 10, 31)).card_is_valid(TODAY)
''',
    "tests/test_fines.py": '''from library.fines import calculate_fine


def test_no_fine_on_time():
    assert calculate_fine(0) == 0.0


def test_fine_one_day_late():
    assert calculate_fine(1) == 0.5


def test_fine_several_days_late():
    assert calculate_fine(6) == 3.0


def test_fine_has_a_maximum():
    assert calculate_fine(100) == 10.0


def test_student_gets_20_percent_off():
    assert calculate_fine(4, student=True) == 1.6
''',
    "tests/test_loans.py": '''from datetime import date

import pytest

from library import loans
from library.books import Book
from library.loans import borrow, days_late, return_book

TODAY = date(2026, 11, 2)


def test_borrow_sets_due_date(catalogue, member):
    loan = borrow(member, catalogue.find("111"), TODAY)
    assert loan.due_on == date(2026, 11, 16)


def test_cannot_borrow_book_on_loan(catalogue, member):
    book = catalogue.find("111")
    borrow(member, book, TODAY)
    with pytest.raises(ValueError):
        borrow(member, book, TODAY)


def test_member_can_borrow_five_books(member):
    for n in range(5):
        borrow(member, Book(str(n), f"Book {n}", "Author"), TODAY)
    assert len(member.loans) == 5


def test_sixth_book_is_refused(member):
    for n in range(5):
        borrow(member, Book(str(n), f"Book {n}", "Author"), TODAY)
    with pytest.raises(ValueError):
        borrow(member, Book("6", "Book 6", "Author"), TODAY)


def test_return_on_time_has_no_fine(catalogue, member):
    loan = borrow(member, catalogue.find("222"), TODAY)
    assert return_book(loan, date(2026, 11, 16)) == 0.0
    assert not catalogue.find("222").on_loan


def test_return_late_book_gives_fine(catalogue, member):
    loan = borrow(member, catalogue.find("222"), TODAY)
    assert return_book(loan, date(2026, 11, 19)) == 1.5


def test_days_late(catalogue, member):
    loan = borrow(member, catalogue.find("333"), TODAY)
    assert days_late(loan, date(2026, 11, 20)) == 4
''',
    "tests/test_reports.py": '''from datetime import date

from library import reports
from library.books import Book
from library.loans import borrow
from library.members import Member

TODAY = date(2026, 11, 2)
CARD = date(2027, 6, 30)


def make_loans():
    """Aisyah borrows 3 books, Ben 2 and Chong 1."""
    aisyah, ben, chong = Member("M1", "Aisyah", CARD), Member("M2", "Ben", CARD), Member("M3", "Chong", CARD)
    people = [aisyah, aisyah, aisyah, ben, ben, chong]
    return [borrow(person, Book(str(n), f"Book {n}", "Author"), TODAY) for n, person in enumerate(people)]


def test_top_borrowers():
    assert reports.top_borrowers(make_loans(), 2) == ["Aisyah", "Ben"]


def test_overdue_loans_oldest_first():
    member = Member("M1", "Aisyah", CARD)
    first = borrow(member, Book("1", "A", "X"), date(2026, 10, 1))
    second = borrow(member, Book("2", "B", "X"), date(2026, 10, 10))
    recent = borrow(member, Book("3", "C", "X"), date(2026, 10, 30))
    late = reports.overdue_loans([second, recent, first], TODAY)
    assert [loan.book.title for loan in late] == ["A", "B"]
''',
}

FIRST_COMMIT = commit(ALI, "First version of the library app", *[write(path, text) for path, text in BASE.items()])


# ---------------------------------------------------------------------------------------------
# Normal commits between the bugs (they change nothing that a tracked test checks)
# ---------------------------------------------------------------------------------------------

N1 = commit(MEI, "Add the library rules to the README", append("README.md", '''
## Library rules

- A loan lasts 14 days.
- A member can have up to 5 books at a time.
- The fine is RM0.50 per late day, up to RM10. Students pay 20% less.
'''))

N2 = commit(SAM, "Add Catalogue.count()",
            append("library/books.py", '''
    def count(self) -> int:
        return len(self.books)
'''),
            append("tests/test_books.py", '''

def test_count(catalogue):
    assert catalogue.count() == 3
'''))

N3 = commit(ALI, "Start a changelog", write("CHANGELOG.md", "# Changelog\n\n- First version of the library app.\n"))

N4 = commit(MEI, "Add short_title() for the screens",
            write("library/text.py", '''"""Small text helpers for the screens."""


def short_title(title: str, width: int = 20) -> str:
    """Cuts a long title and adds '...'."""
    if len(title) <= width:
        return title
    return title[: width - 3] + "..."
'''),
            write("tests/test_text.py", '''from library import text


def test_short_title_keeps_short_titles():
    assert text.short_title("Clean Code") == "Clean Code"


def test_short_title_cuts_long_titles():
    assert text.short_title("The Pragmatic Programmer", 10) == "The Pra..."
'''))

N5 = commit(SAM, "Show a member as name and ID",
            append("library/members.py", '''
    def __str__(self) -> str:
        return f"{self.name} ({self.member_id})"
'''),
            append("tests/test_members.py", '''

def test_member_as_text(member):
    assert str(member) == "Aisyah (M1)"
'''))

N6 = log(ALI, "Top borrowers report for the librarian.")

N7 = commit(MEI, "Add books_by_author()",
            append("library/books.py", '''
    def books_by_author(self, author: str) -> list[Book]:
        return [book for book in self.books if book.author == author]
'''),
            append("tests/test_books.py", '''

def test_books_by_author(catalogue):
    assert [book.isbn for book in catalogue.books_by_author("Robert Martin")] == ["222"]
'''))

N8 = commit(SAM, "Add initials()",
            append("library/text.py", '''

def initials(name: str) -> str:
    """'Siti Aisyah' gives 'SA'."""
    return "".join(part[0].upper() for part in name.split())
'''),
            append("tests/test_text.py", '''

def test_initials():
    assert text.initials("siti aisyah") == "SA"
'''))

N9 = log(SAM, "Catalogue can count books and list books by author.")

N10 = commit(MEI, "Add loans_per_member() report",
             append("library/reports.py", '''

def loans_per_member(loans: list) -> dict[str, int]:
    """How many books each member has borrowed."""
    counts = {}
    for loan in loans:
        counts[loan.member.name] = counts.get(loan.member.name, 0) + 1
    return counts
'''),
             append("tests/test_reports.py", '''

def test_loans_per_member():
    assert reports.loans_per_member(make_loans()) == {"Aisyah": 3, "Ben": 2, "Chong": 1}
'''))

B1 = commit(SAM, "Add requests for book cover pictures",
            edit("requirements.txt", "pytest>=8\n", "pytest>=8\nreqeusts==2.32.3\n"), breaks_build=True)

B2 = commit(SAM, "Remove requests until the cover feature is ready",
            edit("requirements.txt", "pytest>=8\nreqeusts==2.32.3\n", "pytest>=8\n"))

N11 = commit(SAM, "List the modules in the README", append("README.md", '''
## Code

- `library/books.py` books and the catalogue
- `library/members.py` members and library cards
- `library/loans.py` borrowing and returning
- `library/fines.py` late fines
- `library/reports.py` reports for the librarian
'''))

N12 = commit(ALI, "Add clean_isbn()",
             append("library/text.py", '''

def clean_isbn(isbn: str) -> str:
    """Removes spaces and dashes: '978-0 13' gives '978013'."""
    return isbn.replace("-", "").replace(" ", "")
'''),
             append("tests/test_text.py", '''

def test_clean_isbn():
    assert text.clean_isbn("978-0 13") == "978013"
'''))

N13 = log(MEI, "Librarian can choose the loan length.")

N14 = commit(SAM, "Test that students pay nothing on time", append("tests/test_fines.py", '''

def test_student_on_time_pays_nothing():
    assert calculate_fine(0, student=True) == 0.0
'''))

N15 = commit(ALI, "Add count_overdue()",
             append("library/reports.py", '''

def count_overdue(loans: list, today: date) -> int:
    return len(overdue_loans(loans, today))
'''),
             append("tests/test_reports.py", '''

def test_count_overdue():
    assert reports.count_overdue(make_loans(), date(2026, 11, 20)) == 6
'''))

N16 = log(MEI, "Receipt screen shows the returned loan.")

N17 = commit(SAM, "Add plural()",
             append("library/text.py", '''

def plural(count: int, word: str) -> str:
    """plural(1, 'book') gives '1 book', plural(3, 'book') gives '3 books'."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"
'''),
             append("tests/test_text.py", '''

def test_plural():
    assert text.plural(1, "book") == "1 book"
    assert text.plural(3, "book") == "3 books"
'''))

N18 = log(ALI, "Borrowing a book that is on loan shows a message.")

N19 = commit(MEI, "Test search with no match", append("tests/test_books.py", '''

def test_search_with_no_match(catalogue):
    assert catalogue.search("cooking") == []
'''))

N20 = commit(SAM, "Add the team to the README", append("README.md", "\n## Team\n\nAli, Mei and Sam.\n"))

N21 = commit(ALI, "Add is_overdue()",
             append("library/loans.py", '''

def is_overdue(loan: Loan, today: date) -> bool:
    return loan.returned_on is None and today > loan.due_on
'''),
             append("tests/test_loans.py", '''

def test_is_overdue(catalogue, member):
    loan = borrow(member, catalogue.find("333"), TODAY)
    assert not loans.is_overdue(loan, date(2026, 11, 16))
    assert loans.is_overdue(loan, date(2026, 11, 17))
'''))

N22 = log(MEI, "New term settings.")

N23 = commit(SAM, "Add title_case()",
             append("library/text.py", '''

def title_case(title: str) -> str:
    """'clean code' gives 'Clean Code'."""
    return " ".join(word.capitalize() for word in title.split())
'''),
             append("tests/test_text.py", '''

def test_title_case():
    assert text.title_case("clean code") == "Clean Code"
'''))

N24 = commit(ALI, "Write down ideas for later", write("docs/ideas.md", '''# Ideas for later

- Reserve a book that is on loan.
- E-book loans.
- Email a reminder two days before the due date.
'''))

N25 = log(MEI, "Search looks at authors too.")
N26 = log(SAM, "Members can see how many days their card has left.")

N27 = commit(ALI, "Explain how to report a bug", append("README.md", '''
## Found a bug?

Tell the team on Discord with the test name and what you expected.
'''))

N28 = log(SAM, "Book of the day on the home screen.")
N29 = log(MEI, "New member cards.")
N30 = log(SAM, "Tidy the changelog.")


# ---------------------------------------------------------------------------------------------
# The 12 cases
# ---------------------------------------------------------------------------------------------

P01_BUG = commit(ALI, "Give members one day of grace before fines",
                 edit("library/fines.py", "    if days_late > 0:\n", "    if days_late > 1:\n"))

P02_BUG = commit(MEI, "Write top_borrowers as a loop so it is easier to read",
                 edit("library/reports.py", "    return ranked[:n]\n",
                      "    top = []\n    for i in range(1, n):\n        top.append(ranked[i])\n    return top\n"))

P03_BUG = commit(SAM, "Simplify title_of()",
                 edit("library/books.py",
                      '        book = self.find(isbn)\n        if book is None:\n            return "Unknown book"\n'
                      "        return book.title\n",
                      "        return self.find(isbn).title\n"))

P04_BUG = commit(ALI, "Update student discount",
                 edit("library/fines.py", "        fine = fine * (1 - STUDENT_DISCOUNT)\n",
                      "        fine = fine - STUDENT_DISCOUNT\n"))

P05_BUG = commit(MEI, "Let the librarian choose the loan length",
                 edit("library/loans.py", "def borrow(member: Member, book: Book, today: date) -> Loan:\n",
                      "def borrow(member: Member, book: Book, today: date, loan_days: int) -> Loan:\n"),
                 edit("library/loans.py", '    loan_days = load_settings()["loan_days"]\n', ""))

P06_BUG = commit(ALI, "return_book() gives back the loan for the receipt screen",
                 edit("library/loans.py",
                      '-> float:\n    """Marks the book as returned and gives the fine to pay."""',
                      '-> Loan:\n    """Marks the book as returned and gives back the loan for the receipt screen."""'),
                 edit("library/loans.py", "    return calculate_fine(days_late(loan, returned_on))\n",
                      "    loan.fine = calculate_fine(days_late(loan, returned_on))\n    return loan\n"))

P07_BUG = commit(SAM, "Do not crash when a book is already on loan",
                 edit("library/loans.py", '        raise ValueError(f"{book.title} is already on loan")\n',
                      '        print(f"{book.title} is already on loan")\n        return None\n'))

P08_BUG = commit(MEI, "Update settings for the new term",
                 edit("library/settings.json", '"max_loans": 5', '"max_loans": 3'))

P09_BUG = commit(ALI, "Search by author as well as title",
                 edit("library/books.py", "if text in book.title.lower()]",
                      "if text in book.title or text in book.author.lower()]"))
P09_EXTRA = edit("library/books.py", '"""Books whose title contains the text, ignoring capitals."""',
                 '"""Books whose title or author contains the text, ignoring capitals."""')

P10_BUG = commit(SAM, "Add days_left() and tidy the card check",
                 edit("library/members.py", "        return today <= self.card_expires\n",
                      "        return today < self.card_expires\n"))
P10_EXTRA = [
    append("library/members.py", '''
    def days_left(self, today: date) -> int:
        """Days until the card expires (0 if it has expired)."""
        return max(0, (self.card_expires - today).days)
'''),
    append("tests/test_members.py", '''

def test_days_left(member):
    assert member.days_left(date(2027, 6, 20)) == 10
'''),
]


def with_extra(bug, *extra):
    """The guilty commit also contains changes that are not the bug, like real student commits."""
    return {**bug, "extra": list(extra)}


CASES = [
    dict(id="P01", triage="REAL", bug_type="condition_changed", suspect_function="calculate_fine",
         test_id="tests/test_fines.py::test_fine_one_day_late",
         about="calculate_fine() changed days_late > 0 to days_late > 1, so a book returned 1 day late "
               "is no longer fined.",
         before=[N1, N2], bug=P01_BUG, after=[N3],
         fix=undo(ALI, "Fines start on the first late day again", P01_BUG)),

    dict(id="P02", triage="REAL", bug_type="off_by_one", suspect_function="top_borrowers",
         test_id="tests/test_reports.py::test_top_borrowers",
         about="top_borrowers() became a loop over range(1, n), which skips the first name and gives "
               "one name too few.",
         before=[N4], bug=P02_BUG, after=[N5, N6],
         fix=undo(MEI, "Fix the top_borrowers loop", P02_BUG)),

    dict(id="P03", triage="REAL", bug_type="none_check_removed", suspect_function="title_of",
         test_id="tests/test_books.py::test_title_of_missing_book",
         about="title_of() no longer checks for a missing book, so an unknown ISBN raises AttributeError "
               "instead of giving 'Unknown book'.",
         before=[N7, N8], bug=P03_BUG, after=[N9],
         fix=undo(SAM, "title_of() handles a missing book again", P03_BUG)),

    dict(id="P04", triage="REAL", bug_type="wrong_calculation", suspect_function="calculate_fine",
         test_id="tests/test_fines.py::test_student_gets_20_percent_off",
         about="The student discount is taken off as RM0.20 instead of 20 percent, so a RM2.00 fine "
               "becomes RM1.80 instead of RM1.60. A later commit in the range cannot be installed "
               "(typo in requirements.txt), so the bisector must skip it.",
         before=[N10], bug=P04_BUG, after=[B1, B2, N11],
         fix=undo(ALI, "Student discount is 20 percent, not RM0.20", P04_BUG)),

    dict(id="P05", triage="REAL", bug_type="signature_mismatch", suspect_function="borrow",
         test_id="tests/test_loans.py::test_borrow_sets_due_date",
         about="borrow() got a new required parameter loan_days, so every call with three arguments "
               "now raises TypeError.",
         before=[N12], bug=P05_BUG, after=[N13],
         fix=commit(MEI, "loan_days is optional and comes from settings by default",
                    edit("library/loans.py", "today: date, loan_days: int) -> Loan:",
                         "today: date, loan_days: int | None = None) -> Loan:"),
                    edit("library/loans.py", "    loan = Loan(",
                         '    if loan_days is None:\n        loan_days = load_settings()["loan_days"]\n'
                         "    loan = Loan("))),

    dict(id="P06", triage="REAL", bug_type="return_value_changed", suspect_function="return_book",
         test_id="tests/test_loans.py::test_return_late_book_gives_fine",
         about="return_book() now returns the Loan object instead of the fine, so callers that expect "
               "a number get the wrong value.",
         before=[N14, N15], bug=P06_BUG, after=[N16],
         fix=undo(ALI, "return_book() returns the fine again", P06_BUG)),

    dict(id="P07", triage="REAL", bug_type="error_handling_changed", suspect_function="borrow",
         test_id="tests/test_loans.py::test_cannot_borrow_book_on_loan",
         about="borrow() now prints a message and returns None for a book that is already on loan, "
               "instead of raising ValueError.",
         before=[N17], bug=P07_BUG, after=[N18, N19],
         fix=undo(SAM, "Raise an error again for a book already on loan", P07_BUG)),

    dict(id="P08", triage="REAL", bug_type="dependency_config", suspect_function="can_borrow",
         test_id="tests/test_loans.py::test_member_can_borrow_five_books",
         about="settings.json lowers max_loans from 5 to 3. No Python code changed, but a member can "
               "no longer borrow 5 books.",
         before=[N20], bug=P08_BUG, after=[N21],
         fix=undo(MEI, "Loan limit back to 5", P08_BUG)),

    dict(id="P09", triage="REAL", bug_type="other", suspect_function="search",
         test_id="tests/test_books.py::test_search_ignores_capitals",
         about="search() now also looks at the author, but the title check lost .lower(), so searching "
               "'python' no longer finds 'Learning Python'.",
         before=[N22], bug=with_extra(P09_BUG, P09_EXTRA), after=[N23, N24],
         fix=commit(ALI, "Search ignores capitals in titles again",
                    edit("library/books.py", "if text in book.title or", "if text in book.title.lower() or"),
                    append("tests/test_books.py", '''

def test_search_by_author(catalogue):
    assert [book.title for book in catalogue.search("lutz")] == ["Learning Python"]
'''))),

    dict(id="P10", triage="REAL", bug_type="condition_changed", suspect_function="card_is_valid",
         test_id="tests/test_members.py::test_card_valid_on_last_day",
         about="card_is_valid() changed today <= card_expires to today < card_expires, so a card is "
               "refused on its last day. The same commit also adds days_left(), which is fine.",
         before=[N25], bug=with_extra(P10_BUG, *P10_EXTRA), after=[N26],
         fix=undo(SAM, "A card is valid on its last day", P10_BUG)),

    dict(id="P11", triage="FLAKY", bug_type=None, suspect_function=None,
         test_id="tests/test_books.py::test_recommend_gives_an_available_book",
         about="recommend() picks a random available book, but the test expects one particular book, "
               "so it passes about half the time on any commit. Nobody should be blamed.",
         setup=commit(MEI, "Add Book of the day",
                      edit("library/books.py", '"""Books and the catalogue."""\n',
                           '"""Books and the catalogue."""\nimport random\n'),
                      append("library/books.py", '''
    def recommend(self) -> Book | None:
        """A random available book for the 'Book of the day' box."""
        books = self.available()
        return random.choice(books) if books else None
'''),
                      append("tests/test_books.py", '''

def test_recommend_gives_an_available_book(catalogue):
    catalogue.find("111").on_loan = True
    assert catalogue.recommend().title == "Clean Code"
''')),
         after=[N27, N28]),

    dict(id="P12", triage="ENV_DRIFT", bug_type=None, suspect_function=None,
         test_id="tests/test_members.py::test_new_card_is_valid",
         about="The test checks a card that expires on 30 Nov 2026 against today's date. It passed when "
               "it was written and fails on every commit after that day. Nobody should be blamed.",
         setup=commit(ALI, "Test that a new member card works", append("tests/test_members.py", '''

def test_new_card_is_valid():
    card = Member("M9", "New Student", card_expires=date(2026, 11, 30))
    assert card.card_is_valid(date.today())
''')),
         after=[N29, N30]),
]
