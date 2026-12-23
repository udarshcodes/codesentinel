"""Conservative CSS quality checks; absence of a static reference is not proof of dead code."""
import re

import tinycss2


# Conditional or scoped rule lists. Keyframes, font-face and unknown at-rules
# are not selector scopes and must not be interpreted as selectors.
_RULE_GROUPS = {"media", "supports", "layer", "container", "scope", "starting-style", "document"}
_DYNAMIC_SUFFIXES = (
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte",
    ".php", ".rb", ".jsp", ".aspx", ".cshtml", ".razor", ".jinja", ".jinja2",
    ".j2", ".hbs", ".handlebars", ".twig", ".astro", ".liquid", ".ejs",
)
_DYNAMIC_HTML = re.compile(r"<script\b|\bon\w+\s*=|\{\{|\{%|<%|\b(?:x-bind:|v-bind:|:class\s*=|\[class[.\]])", re.I)


def css_dead_class_check_available(sources, source_paths, incomplete=False):
    """Only suggest unused classes for static HTML, never for runtime frameworks.

    Dash/React/etc. can construct class names or emit their own widget markup.
    A textual search cannot establish unused CSS in that situation.
    """
    return (not incomplete
            and any(path.lower().endswith((".html", ".htm")) for path in sources)
            and not any(path.lower().endswith(_DYNAMIC_SUFFIXES) for path in source_paths)
            and not any(_DYNAMIC_HTML.search(source) for path, source in sources.items()
                        if path.lower().endswith((".html", ".htm"))))


def analyze_css(path, source, *, references=None):
    """Return advisory quality findings using parsed rules, not line regexes.

    Each rule list is a separate cascade scope; repeated selectors across
    breakpoints/layers are normal. References=None disables unused-class checks.
    """
    findings = []
    class_lines = {}
    important_lines = []
    repeated = set()

    def add(issue, tool, line, severity="LOW"):
        findings.append({"file": path, "issue": issue, "tool": tool,
                         "line": line, "severity": severity, "category": "quality",
                         "remediation_mode": "manual_review"})

    def walk(nodes, depth=0):
        if depth > 64:
            return
        seen = set()
        for node in nodes:
            if node.type == "declaration" and node.important:
                important_lines.append(node.source_line)
            elif node.type == "qualified-rule":
                # Preserve token boundaries, including whitespace within selectors.
                selector = tinycss2.serialize(node.prelude).strip()
                if selector in seen and selector not in repeated:
                    repeated.add(selector)
                    add(f"Repeated CSS selector '{selector}' in the same rule scope. Review whether the cascade is intentional.",
                        "css_quality_checker", node.source_line)
                seen.add(selector)
                # Limit the unused-class heuristic to simple class selectors.
                # Compound/attribute/pseudo selectors can carry other semantics.
                tokens = [t for t in node.prelude if t.type not in ("whitespace", "comment")]
                if (len(tokens) == 2 and tokens[0].type == "literal" and
                        tokens[0].value == "." and tokens[1].type == "ident"):
                    class_lines.setdefault(tokens[1].value, node.source_line)
                walk(tinycss2.parse_blocks_contents(node.content, skip_comments=True,
                                                    skip_whitespace=True), depth + 1)
            elif node.type == "at-rule" and node.content is not None:
                # parse_blocks_contents supports conditional rules nested in a selector.
                if node.lower_at_keyword in _RULE_GROUPS:
                    walk(tinycss2.parse_blocks_contents(node.content, skip_comments=True,
                                                        skip_whitespace=True), depth + 1)
                elif node.lower_at_keyword in {"font-face", "page", "property"}:
                    # Important declarations count, but these are not selectors.
                    for decl in tinycss2.parse_declaration_list(node.content, skip_comments=True, skip_whitespace=True):
                        if decl.type == "declaration" and decl.important:
                            important_lines.append(decl.source_line)

    walk(tinycss2.parse_stylesheet(source, skip_comments=True, skip_whitespace=True))
    if len(important_lines) > 5:
        add(f"Excessive use of '!important' ({len(important_lines)} occurrences). Review whether the cascade requires these overrides.",
            "css_quality_checker", important_lines[0], "MEDIUM")
    if references is not None:
        for name, line in class_lines.items():
            if name not in references:
                add(f"CSS class '.{name}' has no static references in the scanned sources. Review before removing.",
                    "dead_code_detector", line)
    return findings
