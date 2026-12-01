import re
from html.parser import HTMLParser

HTML_RE = re.compile(r'<[^>]+>')


def strip_html(string: str):
    return HTML_RE.sub('', string)


def description_text(value: str) -> str:
    class DescriptionParser(HTMLParser):
        breaks = {'p', 'div', 'br', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'blockquote', 'pre'}
        hidden = {'script', 'style'}

        def __init__(self):
            super().__init__()
            self.parts = []
            self.skipped = set()

        def handle_starttag(self, tag, attrs):
            if tag in self.hidden:
                self.skipped.add(tag)
            if not self.skipped and tag in self.breaks:
                self.parts.append('\n')

        def handle_endtag(self, tag):
            self.skipped.discard(tag)
            if not self.skipped and tag in self.breaks:
                self.parts.append('\n')

        def handle_data(self, data):
            if not self.skipped:
                self.parts.append(data)

    parser = DescriptionParser()
    parser.feed(value)
    parser.close()
    return '\n'.join(line.strip() for line in ''.join(parser.parts).splitlines() if line.strip())


def bold(text: str) -> str:
    return '<span style="font-weight: bold">{}</span>'.format(text)


def link(url: str) -> str:
    return '<a href="{}">{}</a>'.format(url, url)
