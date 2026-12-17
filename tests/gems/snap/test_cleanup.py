from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import yaml

from dylathleen.gems.snap.cleanup import DependencySnapshot, IncompleteInventory, read_snapshot
from dylathleen.gems.snap.controller import ChangeResult, SnapManager
from dylathleen.gems.snap.model import SnapApplication


class SnapDependencyTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.rows = []
        self.edges = []
        self.client = Mock()
        self.client.mount_directory.return_value = str(self.root)
        self.client.cleanup_inventory.side_effect = lambda: list(self.rows)
        self.client.cleanup_connections.side_effect = lambda: {'established': list(self.edges)}
        self.client.cleanup_changes.return_value = []

    def snap(self, name, revision='1', *, status='active', kind='app', base='none', supplies=None,
             consumes=None, commands=False):
        self.rows.append(dict(name=name, revision=revision, status=status, type=kind, id=name, base=base))
        meta = {'name': name.partition('_')[0], 'base': base, 'type': kind}
        if supplies:
            meta['slots'] = {'share': {'interface': 'content', 'content': supplies}}
        if consumes:
            label, provider = consumes
            plug = {'interface': 'content', 'content': label}
            if provider:
                plug['default-provider'] = provider
            meta['plugs'] = {'consume': plug}
        if commands:
            meta['apps'] = {'app': {'command': 'bin/app'}}
        path = self.root / name / revision / 'meta'
        path.mkdir(parents=True)
        (path / 'snap.yaml').write_text(yaml.safe_dump(meta))

    def test_related_and_shared_providers_include_disconnected_older_consumer(self):
        self.snap('desktop-base', kind='base')
        self.snap('shared', supplies='shared-files')
        self.snap('unique', supplies='unique-files', consumes=('shared-files', 'shared'))
        self.snap('unrelated', supplies='unused')
        self.snap('removed', base='desktop-base', consumes=('unique-files', 'unique'), commands=True)
        self.snap('survivor', commands=True)
        self.snap('survivor', '2', status='installed', consumes=('shared-files', None), commands=True)
        self.edges.append(dict(interface='content', plug={'snap': 'removed'}, slot={'snap': 'unique'}))
        original = read_snapshot(self.client)
        related = original.related_components('removed')
        self.assertEqual({'shared', 'unique'}, related)
        display = original.display_links()
        self.assertEqual({'desktop-base': ('base',), 'unique': ('content', 'default_provider')},
                         {item.identifier: item.kinds for item in display['removed'][0]})
        self.assertEqual(['removed'], [item.identifier for item in display['unique'][1]])
        self.assertEqual(['shared'], [item.identifier for item in display['unique'][0]])
        self.assertEqual(('possible_content',), display['survivor'][0][0].kinds)
        self.rows[:] = [row for row in self.rows if row['name'] != 'removed']
        self.edges.clear()
        self.assertEqual(('unique',), read_snapshot(self.client).plan(related))

    def test_selection_rechecks_transitive_dependencies_and_keeps_component_with_apps(self):
        self.snap('parent', supplies='parent-files', consumes=('child-files', 'child'))
        self.snap('child', supplies='child-files')
        self.snap('service', supplies='service-files', commands=True)
        graph = read_snapshot(self.client)
        self.assertEqual(('parent', 'child'), graph.plan({'parent', 'child', 'service'}))
        self.assertEqual((), graph.plan({'child'}))
        self.assertEqual(('parent',), graph.plan({'parent'}))

    def test_corrupt_state_and_in_progress_change_prevent_cleanup(self):
        self.snap('provider', supplies='lib')
        self.client.cleanup_changes.side_effect = [[], [{'id': '123'}]]
        with self.assertRaises(IncompleteInventory):
            read_snapshot(self.client)
        self.client.cleanup_changes.side_effect = None
        (self.root / 'provider/1/meta/snap.yaml').unlink()
        with self.assertRaises(IncompleteInventory):
            read_snapshot(self.client)

    def test_interface_order_is_irrelevant_but_a_new_connection_invalidates_snapshot(self):
        self.snap('provider', supplies='lib')
        self.snap('app', commands=True)
        link = dict(interface='content', plug={'snap': 'app'}, slot={'snap': 'provider'})
        self.client.cleanup_connections.side_effect = [{'established': []}, {'established': [link]}]
        with self.assertRaises(IncompleteInventory):
            read_snapshot(self.client)

    def test_incompatible_default_provider_is_protected_but_never_proposed(self):
        self.snap('provider', supplies='old-files')
        self.snap('application', consumes=('new-files', 'provider'), commands=True)
        graph = read_snapshot(self.client)
        self.assertEqual(set(), graph.related_components('application'))
        self.assertEqual((), graph.plan({'provider'}))


class SnapCleanupFlowTest(TestCase):
    def setUp(self):
        self.manager = SnapManager(Mock(i18n={'snap.cleanup.title': 'cleanup', 'snap.cleanup.choose': 'choose',
                                               'snap.cleanup.remove': 'remove', 'cancel': 'cancel',
                                               'snap.cleanup.kept': 'Kept {}', 'operation.outcome_unknown': 'unknown'}))
        self.pkg = SnapApplication(id='editor-id', name='editor', app_type='app', app=True)
        self.watcher = Mock(should_stop=Mock(return_value=False))
        self.identities = {'parent': [('1', 'active', 'parent-id', 'app')],
                           'child': [('1', 'active', 'child-id', 'app')]}
        self.current = DependencySnapshot(self.identities, {'parent': {'child'}, 'child': set()},
                                          {'parent': {'child'}, 'child': set()}, {'parent', 'child'})
        self.before = DependencySnapshot({**self.identities, 'editor': [('1', 'active', 'editor-id', 'app')]},
                                         {'editor': {'parent'}, **self.current.dependencies},
                                         {'editor': {'parent'}, **self.current.evidence}, {'parent', 'child'})

    def test_declined_cleanup_keeps_components_and_successful_main_removal(self):
        self.watcher.request_confirmation.return_value = False
        with patch.object(self.manager, '_cleanup_snapshot', side_effect=[self.before, self.current]), \
                patch('dylathleen.gems.snap.controller.snap.is_installed', return_value=True), \
                patch('dylathleen.gems.snap.controller.snapd.is_running', return_value=True), \
                patch.object(self.manager, '_run_change', return_value=ChangeResult(True, '', '4')) as change:
            result = self.manager.uninstall(self.pkg, None, self.watcher, None)
        self.assertTrue(result.success)
        self.assertEqual([self.pkg], result.removed)
        change.assert_called_once()
        self.assertEqual(('editor',), change.call_args.args[0])
        choice, = self.watcher.request_confirmation.call_args.kwargs['components']
        self.assertEqual([], choice.get_selected_values())

    def test_unchecking_the_consumer_protects_its_provider(self):
        def confirm(*args, components, **kwargs):
            choices, = components
            choices.values = {option for option in choices.options if option.value == 'child'}
            return True

        self.watcher.request_confirmation.side_effect = confirm
        with patch.object(self.manager, '_cleanup_snapshot', return_value=self.current), \
                patch.object(self.manager, '_run_change') as change:
            self.assertTrue(self.manager._cleanup_after_removal(self.pkg, self.before, None, self.watcher, [self.pkg]))
        change.assert_not_called()
        self.watcher.print.assert_called_with('Kept child')

    def test_recheck_under_submission_guard_rejects_a_new_consumer(self):
        fresh = DependencySnapshot({**self.identities, 'other': [('1', 'active', 'other-id', 'app')]},
                                   {'other': {'parent'}, **self.current.dependencies},
                                   {'other': {'parent'}, **self.current.evidence}, {'parent', 'child'})

        def confirm(*args, components, **kwargs):
            choice, = components
            choice.values = set(choice.options)
            return True

        def submit(names, watcher, *, verify, **kwargs):
            self.assertEqual(('parent',), names)
            verify()
            self.fail('The changed dependency graph must block submission')

        self.watcher.request_confirmation.side_effect = confirm
        remaining = [self.pkg]
        with patch.object(self.manager, '_cleanup_snapshot', side_effect=[self.current, self.current, fresh]), \
                patch.object(self.manager, '_run_change', side_effect=submit):
            self.assertTrue(self.manager._cleanup_after_removal(self.pkg, self.before, None, self.watcher, remaining))
        self.assertEqual([self.pkg], remaining)
        self.watcher.print.assert_called_with('Kept child, parent')

    def test_standalone_cleanup_rechecks_the_selection_and_reports_removals(self):
        self.manager.i18n['snap.cleanup.choose_standalone'] = 'Choose unused components'
        identities = {**self.identities, 'app': [('1', 'active', 'app-id', 'app')],
                      'shared': [('1', 'active', 'shared-id', 'app')]}
        dependencies = {**self.current.dependencies, 'app': {'shared'}, 'shared': set()}
        components = {'parent', 'child', 'shared'}

        def confirm(*args, components, **kwargs):
            choice, = components
            self.assertEqual({'parent', 'child'}, {option.value for option in choice.options})
            self.assertEqual([], choice.get_selected_values())
            choice.values = set(choice.options)
            return True

        def submit(names, watcher, *, verify, **kwargs):
            verify()
            name, = names
            identities.pop(name)
            return ChangeResult(True, '', '4')

        self.watcher.request_confirmation.side_effect = confirm
        with patch.object(self.manager, '_cleanup_snapshot', side_effect=lambda watcher:
                          DependencySnapshot(identities.copy(), dependencies, {}, components & identities.keys())), \
                patch.object(self.manager, '_run_change', side_effect=submit):
            result = self.manager.clean_unused('test-password', self.watcher)
        self.assertTrue(result.success)
        self.assertEqual(['parent', 'child'], [pkg.name for pkg in result.removed])
        self.assertEqual({'app', 'shared'}, set(identities))
