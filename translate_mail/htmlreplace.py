"""In-place HTML translation (HTML_REPLACE=true).

The original HTML is split into markup and text nodes. Only the text nodes are
sent to the translator; markup, styles, images and layout are copied through
byte-for-byte, so the result looks like the original with translated text.
"""

import html
import re

# Comments (incl. Outlook conditionals), CDATA, doctype/declarations, processing
# instructions, whole <script>/<style> blocks (their code may contain "<", which
# must not be read as a tag), and tags (quoted attribute values may contain ">").
_ATTRS = r"""(?:"[^"]*"|'[^']*'|[^'">])*"""
_TOKEN = re.compile(
    r"(<!--.*?-->|<!\[CDATA\[.*?\]\]>|<![^>]*>|<\?.*?\?>"
    rf"|<script\b{_ATTRS}(?<!/)>.*?</script\s*>|<style\b{_ATTRS}(?<!/)>.*?</style\s*>"
    rf"|</?[A-Za-z][^\s/>]*{_ATTRS}>)",
    re.S | re.I,
)
_TAG_NAME = re.compile(r"<(/?)([A-Za-z][^\s/>]*)")
# Elements whose content is not message text: never translated.
_OPAQUE = {"script", "style", "head", "title", "textarea"}
_COLUMNS = re.compile(r"\t| {3,}")
_LETTER = re.compile(r"[^\W\d_]")
_META_CHARSET = re.compile(r"(?is)(<meta\b[^>]*?charset\s*=\s*[\"']?)[\w.:-]+")


class HtmlTemplate:
    """An HTML document with its translatable text nodes cut out.

    ``texts`` are the unique strings to translate, in document order. Inside <pre>
    the line structure matters, so each line is its own text and the line breaks,
    indentation and blank lines are kept.
    ``render(mapping)`` puts translations back; a text missing from the mapping
    stays in the original language.
    """

    def __init__(self, html_s: str):
        self.pieces: list = []      # str (verbatim markup) or (lead, text, trail)
        self.texts: list[str] = []
        seen = set()
        skip = None                 # name of the opaque element we are inside
        pre = 0                     # nesting depth of <pre>
        for i, part in enumerate(_TOKEN.split(html_s)):
            if i % 2 == 0:          # text between tags
                if skip:
                    self.pieces.append(part)
                    continue
                if pre:
                    nodes = [self._pre_node(l) or l for l in part.split("\n")]
                    self.pieces.append(("pre", nodes))
                else:
                    node = self._node(part)
                    nodes = [node] if node else []
                    self.pieces.append(node or part)
                for _, text, _ in (n for n in nodes if isinstance(n, tuple)):
                    if text not in seen:
                        seen.add(text)
                        self.texts.append(text)
                continue
            self.pieces.append(part)
            m = _TAG_NAME.match(part)
            if not m:
                continue            # comment, doctype, ...
            closing, name = m.group(1) == "/", m.group(2).lower()
            if name in ("script", "style") and not closing and re.search(rf"(?i)</{name}", part):
                continue            # a complete block, already consumed as one token
            if name == "pre" and not skip:
                pre = max(0, pre + (-1 if closing else 1))
            if skip:
                # An unclosed <head> ends where the body starts.
                if (closing and name == skip) or (skip == "head" and name == "body"):
                    skip = None
            elif name in _OPAQUE and not closing and not part.endswith("/>"):
                skip = name

    @staticmethod
    def _node(raw: str):
        s = html.unescape(raw)
        if not _LETTER.search(s):   # whitespace, digits, punctuation, symbols
            return None
        core = s.strip()
        lead, trail = s[: len(s) - len(s.lstrip())], s[len(s.rstrip()):]
        return lead, " ".join(core.split()), trail

    @classmethod
    def _pre_node(cls, line: str):
        # Column layouts (runs of spaces / tabs inside the line) would lose their
        # alignment once translated, so those lines stay as they are.
        if _COLUMNS.search(line.strip()):
            return None
        return cls._node(line)

    @staticmethod
    def _render_node(node, translations):
        lead, text, trail = node
        return lead + html.escape(translations.get(text, text), quote=False) + trail

    def render(self, translations: dict[str, str]) -> str:
        out = []
        for p in self.pieces:
            if isinstance(p, str):
                out.append(p)
            elif p[0] == "pre":
                # Untranslatable lines are kept as the raw source text.
                out.append("\n".join(l if isinstance(l, str) else self._render_node(l, translations)
                                     for l in p[1]))
            else:
                out.append(self._render_node(p, translations))
        # The rebuilt message is UTF-8; a stale <meta charset> would contradict it.
        return _META_CHARSET.sub(r"\1utf-8", "".join(out))
