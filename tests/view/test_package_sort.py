from unittest import TestCase

from dylathleen.gems.appimage.model import AppImage
from dylathleen.view.qt.package_sort import PackageSort, ordered_packages
from dylathleen.view.qt.package_table_model import PackageColumn as Column
from dylathleen.view.qt.view_model import PackageView


def app(name, version=None, description=None, author=None, identity=None):
    return PackageView(AppImage(name=name, version=version, description=description,
                                author=author, catalogue_id=identity), {})


class PackageSortTest(TestCase):
    def test_numeric_runs_case_cyrillic_and_missing_values(self):
        names = ['2', '10', 'a', 'Tool2', 'tool11', 'А', 'Е', 'Ё', 'Ж', 'Я']
        rows = [app(name) for name in reversed(names)] + [app(' ')]
        for descending in (False, True):
            ordered = ordered_packages(rows, PackageSort(Column.NAME, descending))
            self.assertEqual((names[::-1] if descending else names) + [' '], [row.name for row in ordered])

    def test_secondary_keys_stay_ascending_and_blanks_last(self):
        rows = [app('A', '1.10', 'B', 'X'), app('a', '1.2', 'C', 'Z'),
                app('A', '1.2', 'B', 'Y'), app('A', '1.2', 'B', 'X'),
                app('A', None, None, None), app('Z', '1.2', 'B', 'X')]
        for column, expected in (
                (Column.NAME, [5, 3, 2, 1, 0, 4]),
                (Column.VERSION, [0, 3, 2, 1, 5, 4]),
                (Column.DESCRIPTION, [1, 3, 2, 0, 5, 4]),
                (Column.PUBLISHER, [1, 2, 3, 0, 5, 4]),
                (Column.TYPE, [3, 2, 1, 0, 4, 5]),
                (Column.UPDATES, [3, 2, 1, 0, 4, 5])):
            with self.subTest(column=column):
                result = ordered_packages(rows, PackageSort(column, True))
                self.assertEqual([id(rows[i]) for i in expected], list(map(id, result)))

    def test_rank_keeps_backend_only_hits_and_breaks_ties_by_natural_name(self):
        rows = [app('Foo'), app('foo2'), app('Foo10'), app('Afoo'), app('Z', identity='org.Foo'),
                app('Y', author='Foo'), app('X', description='A FOO tool'), app('B')]
        result = ordered_packages(rows[::-1], None, '  FOO ')
        self.assertEqual([row.name for row in rows], [row.name for row in result])
