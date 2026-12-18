import re
from html.parser import HTMLParser


class VisibleEmail(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.stack = [], []

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class", "")
        skip = tag in ("script", "style", "blockquote") or any(c in classes for c in ("gmail_quote", "gmail_signature"))
        if tag not in ("br", "hr", "img", "meta", "link", "input"):
            self.stack.append((tag, skip or any(s for _, s in self.stack)))
        if tag in ("p", "div", "br", "li", "hr") and not any(s for _, s in self.stack):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                self.stack = self.stack[:i]
                break
        if tag in ("p", "div", "li") and not any(s for _, s in self.stack):
            self.parts.append("\n")

    def handle_data(self, data):
        if not any(s for _, s in self.stack):
            self.parts.append(data)


# Markup that real HTML mail carries: closing tags, html/body/br/hr tags, or attributed block tags.
HTML_MARKUP = re.compile(
    r"</(?:html|body|p|div|blockquote|span|table|td|tr|li|ul|ol|a|b|i|u|strong|em|font|h[1-6])\s*>"
    r"|<(?:html|body|br|hr)\b[^>]*>"
    r"|<(?:div|p|blockquote|span)\b[^>]*(?:style|class|dir|id)=",
    re.I)


def _looks_like_html(body):
    """A bare tag name typed in plain text (for example "use <div> here") is not HTML.

    Treating it as HTML would let an unclosed <blockquote> swallow the rest of the message.
    """
    return bool(HTML_MARKUP.search(body))


def clean_body(body):
    """Conservative cleanup. Ambiguous plain-text thread boundaries require review."""
    if _looks_like_html(body):
        html = VisibleEmail()
        html.feed(body)
        body = "".join(html.parts)
    lines = body.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    kept, ambiguous = [], False
    def trailing_request(tail):
        return any(not re.match(r"^\s*>", s) and re.search(r"\?|\b(cancel|refund|change|ship|deliver|need|want|also|return|rembourse|annul|pedido)\w*\b", s, re.I) for s in tail)
    for i, line in enumerate(lines):
        if re.match(r"^\s*>+", line):
            continue
        if re.match(r"^\s*(--\s*|_{5,})$", line):
            ambiguous = trailing_request(lines[i + 1:])
            break
        if re.match(r"^\s*(?:On .+wrote:|Le .+écrit\s*:|El .+escribió:|-{2,}\s*(?:Original Message|Forwarded message).*)$", line, re.I):
            # Never silently drop a bottom-posted request after a quoted thread.
            remaining = [s for s in lines[i + 1:] if s.strip() and not re.match(r"^\s*>|^\s*(From|Sent|To|Subject):", s, re.I)]
            ambiguous = bool(remaining)
            break
        if re.match(r"^\s*(?:This (?:email|message) and any attachments|CONFIDENTIALITY NOTICE|Disclaimer: This email)", line, re.I):
            ambiguous = trailing_request(lines[i:]) or any(s.strip() and not re.match(r"^\s*>", s) for s in lines[i + 1:])
            break
        if re.match(r"^\s*Sent from my (?:iPhone|iPad|Android)", line, re.I):
            ambiguous = any(s.strip() and not re.match(r"^\s*>", s) for s in lines[i + 1:])
            break
        if kept and re.match(r"^\s*(?:Best(?: regards)?|Kind regards|Regards|Thanks|Thank you|Cordialement|Saludos),?\s*$", line, re.I):
            tail = lines[i + 1:]
            if len(tail) <= 4 and all(len(s) < 80 and "?" not in s for s in tail):
                # Restrict inferred signatures to name/title/contact lines. A short
                # imperative after 'Thanks' is still a real request, not a signature.
                def signature_line(s):
                    s = s.strip()
                    return not s or bool(re.fullmatch(r"[^\W\d_][^\W\d_'-]*(?:[ '-][^\W\d_][^\W\d_'-]*){0,3}", s, re.U) and
                                         all(word[0].isupper() for word in s.split())) or bool(re.match(r"^(?:https?://|www\.|[^\s@]+@[^\s@]+$|\+?[\d ()-]{7,}$)", s))
                ambiguous = not all(signature_line(s) for s in tail)
                break
        kept.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip(), ambiguous
