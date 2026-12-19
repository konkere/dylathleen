import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def outline(history):
    """Compare release headings, section boundaries and technical references per entry."""
    for line in history.splitlines():
        if line.startswith('# '):
            yield line
        elif line.startswith('## '):
            yield '##'
        elif line.startswith(('- ', '* ')):
            yield line[0], sorted(re.findall(r'`[^`]+`|https://[^) ]+', line))


class ChangelogTest(unittest.TestCase):
    def test_release_history_matches_in_both_languages(self):
        en, marker, _ = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8').partition('## Historical bauh changes')
        ru, translated, link = (ROOT / 'CHANGELOG.ru.md').read_text(encoding='utf-8').partition(
            '## История изменений bauh')
        self.assertTrue(marker and translated)
        self.assertIn('(CHANGELOG.ru.md)', en)
        self.assertIn('(CHANGELOG.md)', ru)
        self.assertIn('(CHANGELOG.md#historical-bauh-changes)', link)
        self.assertIn('# Dylath-Leen 0.1.0 — 2026-11-20', en.splitlines())
        self.assertEqual(list(outline(en)), list(outline(ru)))
