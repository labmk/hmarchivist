"""An IBAN or account number is found however it was printed and however it is typed (store._fts)."""
import sqlite3

from hmarchivist import store


def _hits(q):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize='unicode61 remove_diacritics 2')")
    c.executemany("INSERT INTO t (rowid, text) VALUES (?, ?)", [
        (1, "Kontoauszug IBAN DE89 3704 0044 0532 0130 00 Saldo"),
        (2, "Lohnabrechnung IBAN DE89370400440532013000"),
        (3, "Rechnung Konto 1234 5678 Kita Sonnenschein")])
    return [r[0] for r in c.execute("SELECT rowid FROM t WHERE t MATCH ? ORDER BY rowid", (store._fts(q),))]


def test_a_number_typed_in_one_piece_finds_it_in_blocks_too():
    assert _hits("DE89370400440532013000") == [1, 2]
    assert _hits("de89370400440532013000") == [1, 2]


def test_a_number_typed_in_blocks_finds_it_in_one_piece_too():
    assert _hits("DE89 3704 0044 0532 0130 00") == [1, 2]


def test_words_stay_words():
    assert _hits("kita sonnenschein") == [3] and _hits("1234 5678") == [3]
    assert _hits("Kontoauszug") == [1]
