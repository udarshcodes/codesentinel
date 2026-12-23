from tools.css_analysis import analyze_css, css_dead_class_check_available


def test_responsive_overrides_are_not_duplicate_selectors():
    css = """
    .hero-logo { width: 120px; }
    @media (max-width: 768px) {
        .hero-logo { width: 60px; }
        @supports (display: grid) { .hero-logo { display: grid; } }
    }
    @media (max-width: 480px) { .hero-logo { width: 40px; } }
    @keyframes example { from { opacity: 0; } to { opacity: 1; } }
    """
    assert analyze_css("responsive.css", css) == []


def test_css_quality_parses_declarations_and_same_scope_repeats():
    css = """/* !important !important !important !important !important !important */
    .hero { content: "!important }"; color: red; }
    .hero { color: blue; }
    """
    findings = analyze_css("style.css", css)
    assert len(findings) == 1
    assert "same rule scope" in findings[0]["issue"]
    assert findings[0]["line"] == 3
    assert findings[0]["remediation_mode"] == "manual_review"
    actual = ".hero { " + "color: red !important; " * 6 + "}"
    assert "6 occurrences" in analyze_css("style.css", actual)[0]["issue"]


def test_static_unused_class_is_advisory_and_reported_once_per_file():
    css = ".active { color: red; } .unused { color: blue; } @media (max-width: 1px) { .unused { color: pink; } }"
    findings = analyze_css("style.css", css, references={"active"})
    assert len(findings) == 1
    assert ".unused" in findings[0]["issue"]
    assert "no static references" in findings[0]["issue"]


def test_runtime_generated_markup_disables_unused_check():
    css = ".glass-panel {} .rc-slider-handle {} .button-clicked {}"
    dash = {"app.py": 'from dash import html, dcc\nhtml.Div(className="glass-panel")\ndcc.Slider()',
            "style.css": css}
    assert not css_dead_class_check_available(dash, dash)
    assert analyze_css("style.css", css) == []
    for name, source in [("index.html", '<script>element.classList.add("button-clicked")</script>'),
                         ("index.html", '<div class="{{ dynamic_class }}">'),
                         ("app.jsx", 'const name = "active";')]:
        sources = {"index.html": '<div class="active"></div>', name: source, "style.css": css}
        assert not css_dead_class_check_available(sources, sources)
    assert css_dead_class_check_available({"index.html": '<div class="active"></div>'}, ["index.html"])
    assert not css_dead_class_check_available({"index.html": "<div>"}, ["index.html"], incomplete=True)
