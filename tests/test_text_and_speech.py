from skillab_router.speech import speak_options, to_speech
from skillab_router.textutil import estimate_tokens, stem, strip_markdown, tokens, truncate_words


def test_tokens_drop_stop_words_and_stem():
    assert tokens("Please write the unit tests") == ["write", "unit", "test"]
    assert stem("emails") == "email" and stem("c++") == "c++"


def test_strip_markdown_removes_links_code_and_marks():
    t = strip_markdown("# Title\n**bold** [site](https://x.y) and \x60code\x60 https://a.b/c\n\x60\x60\x60py\nx=1\n\x60\x60\x60")
    assert "**" not in t and "https" not in t and "site" in t and "x=1" not in t


def test_to_speech_is_short_plain_and_lists_three_items():
    md = "## Plan\n- one\n- two\n- three\n- four\n- five\n\nSee https://example.com for **more**."
    s = to_speech(md)
    assert "one, two and three, plus 2 more." in s
    assert "http" not in s and "#" not in s and "*" not in s


def test_to_speech_truncates():
    s = to_speech("word " * 100, max_words=10)
    assert len(s.split()) == 10 and s.endswith("...")


def test_speak_options():
    assert speak_options(["Refine the result (shorter).", "Try another"]) == "You can say: refine the result or try another."
    assert speak_options([]) == ""


def test_misc_helpers():
    assert truncate_words("a b c", 5) == "a b c"
    assert estimate_tokens("x" * 400) == 100
