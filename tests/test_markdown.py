from app import markdown_filter


def test_empty_input():
    assert markdown_filter("") == ""
    assert markdown_filter(None) == ""


def test_basic_markdown_renders():
    assert "<strong>bold</strong>" in markdown_filter("**bold**")


def test_script_tags_are_stripped():
    out = markdown_filter("hi <script>alert(1)</script>")
    assert "<script" not in out.lower()


def test_event_handlers_are_stripped():
    out = markdown_filter('<img src="x" onerror="alert(1)">')
    assert "onerror" not in out.lower()


def test_javascript_urls_are_stripped():
    out = markdown_filter("[x](javascript:alert(1))")
    assert "javascript:" not in out.lower()


def test_youtube_embed_shortcode():
    out = markdown_filter("[youtube:abc123]")
    assert "youtube.com/embed/abc123" in out


def test_links_open_in_new_tab_safely():
    out = markdown_filter("[x](https://example.com)")
    assert 'rel="noopener noreferrer"' in out
