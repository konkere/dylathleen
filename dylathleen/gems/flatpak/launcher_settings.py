import os
import re
from html import escape
from pathlib import Path

from dylathleen.api.abstract.view import (FormComponent, InputOption, MessageType, MultipleSelectComponent,
                                         SelectViewType, SingleSelectComponent, TextComponent, TextInputComponent,
                                         TextInputType)
from dylathleen.commons.command_launcher import (LauncherError, LauncherStore, SHELL_WORDS, SYSTEM_PATH,
                                                collision, command_name)
from dylathleen.daemon import client
from dylathleen.gems.flatpak.launchers import FlatpakTarget

RUNNER_PROCESSES = ('xfce4-appfinder', 'krunner', 'gnome-shell', 'cinnamon', 'mate-panel', 'lxqt-runner',
                    'xfce4-session', 'plasmashell', 'lxqt-session')


def path_directories(value, cwd):
    return tuple(dict.fromkeys(Path(os.path.abspath(cwd / part)).resolve() for part in value.split(os.pathsep)))


def desktop_path():
    """Prefer the run dialog's environment, then the matching desktop session."""
    display = {key: os.environ[key] for key in ('DISPLAY', 'WAYLAND_DISPLAY') if os.environ.get(key)}
    if not display:
        return None
    found = {}
    for process in Path('/proc').iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != os.geteuid():
                continue
            name = (process / 'comm').read_text().strip()
            if name not in RUNNER_PROCESSES:
                continue
            env = dict(item.split('=', 1) for item in os.fsdecode((process / 'environ').read_bytes()).split('\0')
                       if '=' in item)
            session = os.environ.get('XDG_SESSION_ID')
            if ('PATH' in env and all(env.get(key) == value for key, value in display.items())
                    and (not session or not env.get('XDG_SESSION_ID') or env['XDG_SESSION_ID'] == session)):
                found[name] = path_directories(env['PATH'], (process / 'cwd').resolve(strict=True))
        except (OSError, ValueError):
            continue
    return next((found[name] for name in RUNNER_PROCESSES if name in found), None)


def suggested_name(app_id, directories):
    base = re.sub(r'[^a-z0-9._-]', '-', app_id.rsplit('.', 1)[-1].lower()).strip('._-')[:48] or 'app'
    for name in (base, base + '-flatpak', *(f'{base}-flatpak-{n}' for n in range(2, 100))):
        if name not in SHELL_WORDS and not collision(name, directories):
            return name
    return base


class LauncherSettings:
    def __init__(self, i18n):
        self.i18n = i18n
        self.title = i18n['flatpak.launcher.title']
        self.creator = os.geteuid()
        self.stores = {'user': LauncherStore.user(), 'system': LauncherStore.system()}

    def label(self, key):
        return self.i18n['flatpak.launcher.' + key]

    def confirm(self, watcher, action, components, body='', confirmation_button=True):
        return watcher.request_confirmation(self.title, body, components=components, window_cancel=True,
                                            confirmation_label=self.label(action),
                                            deny_label=self.i18n['cancel'] if confirmation_button else self.label('close'),
                                            confirmation_button=confirmation_button, max_width=700)

    def error(self, watcher, error, default='failed', level=MessageType.ERROR):
        if isinstance(error, client.AuthorizationDenied):
            key = 'denied'
        else:
            code = str(error)
            key = code if code in ('invalid_name', 'invalid_target', 'unsafe_directory', 'changed',
                                   'modified', 'collision') else default
        message = self.label(key)
        if key in ('failed', 'denied', 'cleanup_failed') and str(error):
            message += '\n' + str(error)
        watcher.show_message(self.title, escape(message).replace('\n', '<br>'), level)

    def configure(self, package, watcher):
        try:
            target = FlatpakTarget.for_package(package)
            return self._configure(target, watcher)
        except Exception as error:
            self.error(watcher, error)
            return False

    def _configure(self, target, watcher):
        options = [InputOption(self.label('new'), (None, None, False))]
        for scope, store in self.stores.items():
            try:
                records = store.list(target.key, self.creator)
            except OSError:
                # The other scope can still be managed. Saving in this one reports its error.
                continue
            for record in records:
                label_scope = self.label(scope)
                options.append(InputOption(self.label('existing').format(record.name, label_scope),
                                           (scope, record, False)))
                if record.intact:
                    options.append(InputOption(self.label('remove_option').format(record.name, label_scope),
                                               (scope, record, True)))

        scope, record, remove = options[0].value
        if len(options) > 1:
            selection = SingleSelectComponent(SelectViewType.COMBO, self.label('title'), options, options[0],
                                              max_width=430)
            if not self.confirm(watcher, 'continue', [FormComponent([selection], spaces=False)]):
                return False
            scope, record, remove = selection.get_selected()
        if record:
            path = self.stores[scope].path / record.name
            if not record.intact:
                self.confirm(watcher, 'close', self.preview(path, record.contents), self.label('modified'), False)
                return False
            if remove:
                if not self.confirm(watcher, 'remove', self.preview(path, record.contents), self.label('remove_prompt')):
                    return False
                if scope == 'user':
                    self.stores[scope].remove(record.name, record.revision, target.key, self.creator)
                else:
                    client.change_flatpak_launcher('remove', target, record.name, revision=record.revision)
                return True
        return self.edit(watcher, target, scope, record)

    def preview(self, path, contents):
        return [TextInputComponent(self.label('path'), str(path), read_only=True, id_='launcher_path'),
                TextInputComponent(self.label('script'), contents, read_only=True, min_height=120, max_height=140,
                                   type_=TextInputType.MULTIPLE_LINES, id_='launcher_script', capitalize_label=False)]

    def edit(self, watcher, target, scope, record):
        inherited = path_directories(os.environ.get('PATH', os.defpath), Path.cwd())
        graphical = desktop_path()
        protected = tuple(dict.fromkeys((*SYSTEM_PATH, *(s.path for s in self.stores.values()),
                                         *inherited, *(graphical or ()))))
        previous = record.name if record else ''
        name = TextInputComponent(self.label('name'), previous or suggested_name(target.id, protected),
                                  min_width=175, id_='launcher_name')
        ssh_option = InputOption(self.label('ssh'), True)
        ssh = MultipleSelectComponent(None, [ssh_option], {ssh_option} if record and record.ssh else None,
                                      spaces=False, id_='launcher_ssh')
        body = self.label('warning')
        scope_field = None
        fields = [name]
        if not record:
            areas = [InputOption('~/.local/bin', 'user'), InputOption('/usr/local/bin', 'system')]
            scope_field = SingleSelectComponent(SelectViewType.COMBO, self.label('scope'), areas, areas[0])
            fields.append(scope_field)
        if record:
            body += '<br>' + escape(str(self.stores[scope].path / previous))
        while True:
            form = [FormComponent(fields, spaces=False), ssh]
            if record:
                form += self.preview(self.stores[scope].path / previous, record.contents)[1:]
            continued = self.confirm(watcher, 'preview', form, body)
            name.observers.clear()
            if not continued:
                return False
            try:
                new_name = command_name(name.get_value().strip())
                location = scope if record else scope_field.get_selected()
                path = self.stores[location].path / new_name
                if collision(new_name, protected, path if new_name == previous else None):
                    raise LauncherError('collision')
            except LauncherError as error:
                self.error(watcher, error)
                continue

            forwarding = bool(ssh.values)
            contents = target.script(forwarding)
            status = self.path_status(path, inherited, graphical)
            preview = self.preview(path, contents) + [TextComponent(status, word_wrap=True)]
            if self.confirm(watcher, 'save', preview):
                revision = record.revision if record else ''
                if location == 'user':
                    self.stores[location].save(new_name, target.key, self.creator, forwarding, contents,
                                               previous, revision, protected=protected)
                else:
                    client.change_flatpak_launcher('save', target, new_name, previous, revision, forwarding)
                return True

    def path_status(self, path, inherited, graphical):
        directory = path.parent.resolve()
        terminal = self.label('path_visible' if directory in inherited else 'path_missing')
        desktop = self.label('path_unknown' if graphical is None else
                             'path_visible' if directory in graphical else 'path_missing')
        return '<br>'.join((self.label('terminal_path').format(terminal), self.label('desktop_path').format(desktop),
                            self.label('path_help').format(escape(path.name))))

    def cleanup(self, package, watcher):
        try:
            target = FlatpakTarget.for_package(package)
        except LauncherError:
            return
        try:
            store = self.stores['user']
            if any(record.intact for record in store.list(target.key, self.creator)):
                store.prune(target.key, self.creator)
        except OSError as error:
            self.error(watcher, error, 'cleanup_failed', MessageType.WARNING)
        try:
            owner = self.creator if target.installation == 'user' else None
            if any(record.intact for record in self.stores['system'].list(target.key, owner)):
                client.change_flatpak_launcher('prune', target)
        except Exception as error:
            self.error(watcher, error, 'cleanup_failed', MessageType.WARNING)
