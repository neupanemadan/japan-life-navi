from app.index.tokenize import MAX_TOKEN_CHARS, token_string, tokens


def test_compounds_and_their_parts_are_both_kept() -> None:
    words = tokens("在留カード")
    assert {"在留", "カード", "在留カード"} <= set(words)


def test_spelling_variants_share_a_normalised_form() -> None:
    assert "届け出" in tokens("届出") and "届け出" in tokens("届け出")
    assert "年金" in tokens("ねんきん")


def test_full_width_and_half_width_are_the_same() -> None:
    assert tokens("１４日以内") == tokens("14日以内")
    assert tokens("ﾈﾝｷﾝ") == tokens("ネンキン")


def test_particles_symbols_and_spaces_are_dropped() -> None:
    words = tokens("在留カードの届出は、14日以内に。")
    assert not {"の", "は", "に", "、", "。", " "} & set(words)


def test_english_words_stay_english_without_stopwords() -> None:
    assert tokens("How do I file a Tax return? e-Tax 3.5%") == [
        "file",
        "tax",
        "return",
        "e-tax",
        "3.5",
    ]


def test_query_syntax_characters_never_reach_a_token() -> None:
    words = tokens("年金 | 雇用 & !(在留) <-> 'x' :*")
    assert all(not set("|&!()<>':*\\ ") & set(w) for w in words)
    assert {"年金", "雇用", "在留"} <= set(words)


def test_token_string_is_space_separated_and_has_no_duplicates() -> None:
    s = token_string("年金 年金 年金")
    assert s == "年金"
    assert all(len(w) <= MAX_TOKEN_CHARS for w in token_string("あ" * 500).split())
