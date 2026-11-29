import dataclasses

import pytest

from translate_mail.config import ConfigError, env_flag
from translate_mail.htmlreplace import HtmlTemplate
from translate_mail.message import _walk_own_parts, parse, to_bytes
from translate_mail.worker import BATCH_ITEMS, AccountWorker

from .conftest import FakeIMAP, FakeTranslator, make_mail

DOC = (
    '<!DOCTYPE html><html><head><meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1">'
    "<title>Hallo</title><style>.a > b { color: red }</style></head>"
    '<body bgcolor="#fff"><!-- Kommentar hier --><table><tr><td class="x" title="a>b">\n'
    "  Hallo <b>Welt</b>, wie geht es dir?\n</td></tr></table>"
    '<p>Hallo &amp; willkommen&nbsp;</p><p>2024 &mdash; 42</p>'
    '<script>var s = "Nicht übersetzen";</script><img src="cid:logo" alt="Logo"></body></html>'
)


def tr(texts):
    return {t: f"EN({t})" for t in texts}


def test_extracts_only_visible_text():
    tpl = HtmlTemplate(DOC)
    assert tpl.texts == ["Hallo", "Welt", ", wie geht es dir?", "Hallo & willkommen"]


def test_render_keeps_markup_and_replaces_text():
    tpl = HtmlTemplate(DOC)
    out = tpl.render(tr(tpl.texts))
    assert "<b>EN(Welt)</b>" in out
    assert "EN(Hallo &amp; willkommen)" in out
    assert "\n  EN(Hallo) <b>" in out                      # surrounding whitespace survives
    assert '<td class="x" title="a>b">' in out             # ">" inside an attribute value
    assert "<!-- Kommentar hier -->" in out and "Nicht übersetzen" in out
    assert "<title>Hallo</title>" in out and ".a > b { color: red }" in out
    assert 'src="cid:logo"' in out and "2024 &mdash; 42" in out
    assert "charset=utf-8" in out and "iso-8859-1" not in out


def test_render_without_translation_is_equivalent():
    tpl = HtmlTemplate(DOC)
    out = tpl.render({})
    assert "Hallo <b>Welt</b>, wie geht es dir?" in out


def test_translation_is_escaped():
    tpl = HtmlTemplate("<p>Hallo</p>")
    assert tpl.render({"Hallo": "a <b> & c"}) == "<p>a &lt;b&gt; &amp; c</p>"


def test_unclosed_head_ends_at_body():
    tpl = HtmlTemplate("<html><head><meta charset=x><body><p>Hallo Welt</p></body></html>")
    assert tpl.texts == ["Hallo Welt"]


def test_no_text_nodes():
    assert HtmlTemplate('<img src="x.png"><p>&nbsp; 123 </p>').texts == []


def test_duplicate_texts_translated_once():
    assert HtmlTemplate("<p>Abmelden</p><p>Abmelden</p>").texts == ["Abmelden"]


@pytest.mark.parametrize("value,expected", [
    (None, False), ("", False), ("true", True), (" TRUE ", True), ("1", True), ("yes", True),
    ("on", True), ("false", False), ("0", False), ("off", False)])
def test_env_flag(value, expected):
    env = {} if value is None else {"HTML_REPLACE": value}
    assert env_flag(env, "HTML_REPLACE") is expected


def test_env_flag_rejects_typos():
    with pytest.raises(ConfigError, match="HTML_REPLACE"):
        env_flag({"HTML_REPLACE": "ture"}, "HTML_REPLACE")


# ---- worker ----------------------------------------------------------------

HTML_MAIL = ('<html><head><style>p{color:red}</style></head><body><p>Hallo <b>Welt</b>, das Treffen '
             'ist am Donnerstag.</p><img src="cid:logo@x"></body></html>')


def setup_worker(account, tcfg, tmp_path, translator=None, **kw):
    acct = dataclasses.replace(account, process_existing=True)
    imap = FakeIMAP(folders=("INBOX", "Pending"))
    w = AccountWorker(acct, translator or FakeTranslator(), tcfg, state_dir=tmp_path, **kw)
    w.setup(imap)
    return w, imap


def deliver(w, imap, raw):
    imap.deliver("Pending", raw)
    imap.select_folder("Pending")
    w.process_pending(imap)
    return parse(imap.msgs("INBOX")[0]["raw"])


def test_html_replace_message_looks_like_original(account, tcfg, tmp_path):
    w, imap = setup_worker(account, tcfg, tmp_path, html_replace=True)
    out = deliver(w, imap, make_mail(html=HTML_MAIL))
    html_out = out.get_body(("html",)).get_content()
    assert "<p>EN(Hallo) <b>EN(Welt)</b>EN(, das Treffen ist am Donnerstag.)</p>" in html_out
    assert "p{color:red}" in html_out and "mail-translate" not in html_out
    assert "Original message" not in html_out
    plain = out.get_body(("plain",)).get_content()
    assert "EN(Welt)" in plain and "Original message" not in plain
    assert out["Subject"].startswith("[de→EN] EN(") and out["X-Translated-From"] == "de"
    assert [p.get_filename() for p in out.iter_attachments()] == ["original.eml"]


def test_html_replace_batches_and_reuses_source(account, tcfg, tmp_path):
    t = FakeTranslator()
    w, imap = setup_worker(account, tcfg, tmp_path, translator=t, html_replace=True)
    paragraphs = "".join(f"<p>Satz Nummer {chr(97 + i % 26)}{i}</p>" for i in range(BATCH_ITEMS * 2))
    deliver(w, imap, make_mail(html=f"<html><body>{paragraphs}</body></html>"))
    assert len(t.calls) == 3                       # subject + 80 nodes = 81 items, 40 per request
    assert all(len(c) <= BATCH_ITEMS for c in t.calls)
    assert t.sources == [None, "de", "de"]


def test_html_replace_respects_max_chars(account, tcfg, tmp_path):
    tcfg = dataclasses.replace(tcfg, max_chars=100)
    w, imap = setup_worker(account, tcfg, tmp_path, html_replace=True)
    html_in = "<html><body><p>" + "Erster Satz hier. " * 5 + "</p><p>Zweiter langer Absatz " * 1 + "x" * 100 + "</p></body></html>"
    out = deliver(w, imap, make_mail(html=html_in))
    html_out = out.get_body(("html",)).get_content()
    assert "EN(Erster" in html_out and "EN(Zweiter" not in html_out and "Zweiter langer" in html_out


def test_html_replace_off_keeps_classic_layout(account, tcfg, tmp_path):
    w, imap = setup_worker(account, tcfg, tmp_path)
    out = deliver(w, imap, make_mail(html=HTML_MAIL))
    assert "Original message" in out.get_body(("html",)).get_content()


def test_html_replace_plain_only_mail_uses_classic_layout(account, tcfg, tmp_path):
    w, imap = setup_worker(account, tcfg, tmp_path, html_replace=True)
    out = deliver(w, imap, make_mail())
    assert "Original message" in out.get_body(("html",)).get_content()


def test_html_replace_embeds_inline_images(account, tcfg, tmp_path):
    w, imap = setup_worker(account, tcfg, tmp_path, html_replace=True)
    raw = make_mail(html=HTML_MAIL)
    msg = parse(raw)
    html_part = msg.get_body(("html",))
    html_part.add_related(b"\x89PNG", maintype="image", subtype="png", cid="<logo@x>")
    out = deliver(w, imap, to_bytes(msg))
    own = [p for p in _walk_own_parts(out) if p.get_content_maintype() == "image"]
    assert [p["Content-ID"] for p in own] == ["<logo@x>"]


def test_script_and_style_code_with_angle_brackets_is_opaque():
    # "<b" inside code must not be read as a tag that swallows </script>.
    h = ("<script>if (a<b) {x=1}</script><style>p>a{c:red}</style>"
         "<p>Hallo Welt</p><script src=x /><p>Guten Tag</p>")
    t = HtmlTemplate(h)
    assert t.texts == ["Hallo Welt", "Guten Tag"]
    out = t.render({"Hallo Welt": "Hello world", "Guten Tag": "Good day"})
    assert out == h.replace("Hallo Welt", "Hello world").replace("Guten Tag", "Good day")


def test_pre_keeps_line_structure():
    h = "<pre>Hallo Welt\n\n    Guten Tag\r\n-----\nName      Preis\n</pre><p>Hallo Welt</p>"
    t = HtmlTemplate(h)
    # One text per line; dashes and the column-aligned line are left alone.
    assert t.texts == ["Hallo Welt", "Guten Tag"]
    out = t.render({"Hallo Welt": "Hello world", "Guten Tag": "Good day & more"})
    assert out == ("<pre>Hello world\n\n    Good day &amp; more\r\n-----\nName      Preis\n</pre>"
                   "<p>Hello world</p>")


def test_pre_with_inline_tags_and_nesting():
    h = "<pre>Eins <b>Zwei</b>\nDrei</pre><div>Vier\nFünf</div>"
    t = HtmlTemplate(h)
    assert t.texts == ["Eins", "Zwei", "Drei", "Vier Fünf"]
    out = t.render({"Eins": "One", "Zwei": "Two", "Drei": "Three", "Vier Fünf": "Four Five"})
    assert out == "<pre>One <b>Two</b>\nThree</pre><div>Four Five</div>"
