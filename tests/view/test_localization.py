import re
from collections import Counter
from pathlib import Path
from string import Formatter
from unittest import TestCase

from dylathleen import ROOT_DIR
from dylathleen.view.core.gems import SUPPORTED
from dylathleen.view.util.translation import get_available_keys, get_locale_keys


LANGUAGES = {'ca', 'de', 'en', 'es', 'fr', 'it', 'pt', 'ru', 'tr', 'zh'}
MAIN_LOCALES = Path(ROOT_DIR) / 'view' / 'resources' / 'locale'
LOCALE_DIRS = (
    MAIN_LOCALES, MAIN_LOCALES / 'about', MAIN_LOCALES / 'tray',
    *(Path(ROOT_DIR) / 'gems' / backend / 'resources' / 'locale' for backend in SUPPORTED),
)


def substitutions(text):
    fields = [(name, spec, conversion) for _, name, spec, conversion in Formatter().parse(text)
              if name is not None]
    percent = re.findall(r'%%|%\([^)]+\)[a-zA-Z]|%[a-zA-Z]', text)
    return Counter(fields), percent


def markup(text):
    return re.findall(r'</?[a-zA-Z][^>]*>|&(?:#\w+|\w+);|\\[nr]|[↗→]', text)


def technical_literals(text):
    return Counter(re.findall(r'https?://[A-Za-z./]+|/usr/bin/deb-get|marcosnils/bin|owner/project|\.flatpak(?:ref)?|'
                              r'command -v|snap tasks|snap changes|gpgv|aria2c?|axel|Alt\+F2|SHA-256|X11|PATH', text))


class LocalizationTest(TestCase):
    def read_catalogue(self, path):
        self.assertTrue(path.is_file(), f'Missing locale: {path}')
        result = {}
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            key, separator, value = (part.strip() for part in line.partition('='))
            self.assertTrue(separator and key and value, f'{path}: invalid entry {line!r}')
            self.assertNotIn(key, result, f'{path}: duplicate key {key}')
            result[key] = value
        self.assertEqual(result, get_locale_keys(path.name, str(path.parent))[1])
        return result

    def test_all_catalogues_cover_the_same_keys_and_keep_formatting(self):
        self.assertEqual(LANGUAGES, get_available_keys())
        for directory in LOCALE_DIRS:
            with self.subTest(directory=directory):
                self.assertEqual(LANGUAGES, {path.name for path in directory.iterdir()
                                            if re.fullmatch(r'[a-z]{2}', path.name) and path.is_file()})
            reference = self.read_catalogue(directory / 'en')
            self.assertTrue(reference, f'Empty catalogue: {directory}')
            for language in sorted(LANGUAGES - {'en'}):
                with self.subTest(directory=directory, language=language):
                    translated = self.read_catalogue(directory / language)
                    self.assertEqual(reference.keys(), translated.keys())
                    for key, text in reference.items():
                        with self.subTest(key=key):
                            self.assertEqual(substitutions(text), substitutions(translated[key]))
                            self.assertEqual(markup(text), markup(translated[key]))
                            self.assertLessEqual(technical_literals(text), technical_literals(translated[key]))

    def test_save_actions_use_the_same_label(self):
        for language in sorted(LANGUAGES):
            with self.subTest(language=language):
                labels = get_locale_keys(language)[1]
                self.assertEqual(labels['prefs.save'], labels['launch.save'])
                self.assertEqual(labels['prefs.save'], labels['launcher.save'])

    def test_queue_cancellations_are_labelled_as_cancelled(self):
        # These counters previously described publication, a summary or resolution.
        for language, term in (('de', 'Abgebrochen'), ('fr', 'Annulé'), ('tr', 'İptal')):
            with self.subTest(language=language):
                labels = get_locale_keys(language)[1]
                counter = labels['progress.queue.cancelled'].format(count=3)
                self.assertIn(term.casefold(), counter.casefold())
                self.assertIn('3', counter)

    def test_stop_modes_and_update_states_remain_distinguishable(self):
        groups = (
            ('operation.cancel', 'operation.stop_queue', 'operation.stop_observing', 'operation.stop_after_current'),
            ('operation.result.cancelled', 'operation.result.observation_stopped', 'operation.result.success'),
            ('progress.queue.cancelled', 'progress.queue.unknown', 'progress.queue.pending'),
            ('inspector.last_attempt', 'inspector.last_check'),
            ('check.unsupported', 'check.unconfigured', 'check.pinned', 'check.error', 'check.disabled'),
        )
        for language in sorted(LANGUAGES):
            labels = get_locale_keys(language)[1]
            for keys in groups:
                with self.subTest(language=language, keys=keys):
                    self.assertEqual(len(keys), len({labels[key].casefold() for key in keys}))
