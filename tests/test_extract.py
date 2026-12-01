from webdata.extract import links, readable_text, tables

ARTICLE = """
<html><head><title>  Sample   article </title><style>.x{color:red}</style></head>
<body>
  <nav><a href="/">Home</a> <a href="/about">About</a></nav>
  <main>
    <h1>Main heading</h1>
    <p>First paragraph with <b>bold</b> text and a <a href="/x">link</a>.</p>
    <script>console.log('ignored')</script>
    <h2>Details</h2>
    <ul><li>One</li><li>Two</li></ul>
    <p>Price: <span>£51.77</span></p>
  </main>
  <footer>Copyright footer</footer>
</body></html>
"""


def test_readable_text_keeps_structure_and_drops_noise():
    title, text, truncated = readable_text(ARTICLE)
    assert title == "Sample article"
    assert not truncated
    lines = text.splitlines()
    assert lines[0] == "# Main heading"
    assert "First paragraph with bold text and a link." in lines
    assert "## Details" in lines and "- One" in lines and "- Two" in lines
    assert "Price: £51.77" in lines
    for noise in ("console.log", "color:red", "Copyright footer", "About"):
        assert noise not in text


def test_listing_pages_with_many_articles_keep_every_item():
    listing = """<html><body><header>Shop</header>
      <article><h3>A Light in the Attic</h3><p>£51.77</p></article>
      <article><h3>Tipping the Velvet</h3><p>£53.74</p></article>
    </body></html>"""
    _, text, _ = readable_text(listing)
    assert text.splitlines() == [
        "Shop", "---", "### A Light in the Attic", "£51.77", "---", "### Tipping the Velvet", "£53.74",
    ]


def test_visual_only_ratings_and_labels_become_text():
    page = """<body>
      <p class="star-rating Three"><i class="icon-star"></i><i class="icon-star"></i></p>
      <span aria-label="4.5 out of 5 stars"></span>
      <p class="rating"></p>
    </body>"""
    assert readable_text(page)[1].splitlines() == ["Rating: Three", "4.5 out of 5 stars"]


def test_truncated_link_text_is_expanded_from_the_title():
    page = """<body>
      <h3><a href="/1" title="A Light in the Attic">A Light in the ...</a></h3>
      <h3><a href="/2" title="Something else">Sharp Objects</a></h3>
      <h3><a href="/3" title="Different book">Sapiens: A Brief ...</a></h3>
    </body>"""
    assert readable_text(page)[1].splitlines() == [
        "### A Light in the Attic", "### Sharp Objects", "### Sapiens: A Brief ...",
    ]


def test_a_single_article_is_used_as_the_content():
    page = "<body><div>Site menu</div><article><h1>Story</h1><p>Body text.</p></article></body>"
    assert readable_text(page)[1] == "# Story\nBody text."


def test_readable_text_truncates_at_a_line_boundary():
    _, text, truncated = readable_text(ARTICLE, max_chars=30)
    assert truncated
    assert text == "# Main heading"


TABLES = """
<table><tr><td>layout</td></tr></table>
<table>
  <caption>Cities [1]</caption>
  <thead>
    <tr><th rowspan="2">City</th><th colspan="2">Population</th></tr>
    <tr><th>City proper</th><th>Metro [a]</th></tr>
  </thead>
  <tbody>
    <tr><td>Jakarta</td><td>10,154,134 [14]</td><td>33,430,285</td></tr>
    <tr><td>Dhaka</td><td>10,295,407</td></tr>
  </tbody>
</table>
<table>
  <tr><td>a</td><td rowspan="2">shared</td></tr>
  <tr><td>b</td></tr>
</table>
"""


def test_tables_merge_multi_row_headers_and_expand_spans():
    first, second = tables(TABLES)
    assert first["caption"] == "Cities"
    assert first["columns"] == ["City", "Population / City proper", "Population / Metro"]
    assert first["rows"] == [["Jakarta", "10,154,134", "33,430,285"], ["Dhaka", "10,295,407", ""]]
    assert first["total_rows"] == 2
    assert second["columns"] == ["Column 1", "Column 2"]
    assert second["rows"] == [["a", "shared"], ["b", "shared"]]


def test_tables_respect_limits():
    assert len(tables(TABLES, max_tables=1)) == 1
    assert tables(TABLES, max_rows=1)[0]["rows"] == [["Jakarta", "10,154,134", "33,430,285"]]


LINKS = """
<a href="/catalogue/book_1/index.html"><img src="c.jpg" alt="A Light in the Attic"></a>
<a href="/catalogue/book_1/index.html" title="A Light in the Attic">A Light in the ...</a>
<a href="https://example.org/next">Next page</a>
<a href="javascript:void(0)">Script</a>
<a href="mailto:someone@example.org">Mail</a>
<a href="#top">Top</a>
"""


def test_links_are_absolute_unique_and_filterable():
    found = links(LINKS, "http://books.toscrape.com/index.html")
    assert found == [
        {"text": "A Light in the Attic", "url": "http://books.toscrape.com/catalogue/book_1/index.html"},
        {"text": "Next page", "url": "https://example.org/next"},
    ]
    assert links(LINKS, "http://books.toscrape.com/", contains="next") == [found[1]]
    assert links(LINKS, "http://books.toscrape.com/", limit=1) == [found[0]]
