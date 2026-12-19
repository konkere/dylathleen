"""Use libflatpak for exact user deployments and retain the CLI for interactive paths."""
import logging
import os
import re
from html import escape
from threading import Event, Thread
from time import monotonic

from dylathleen.api.abstract.view import InputOption, SelectViewType, SingleSelectComponent, TextComponent
from dylathleen.api.progress import Phase, Progress, StopMode
from dylathleen.commons.system import ProcessHandler
from dylathleen.daemon.client import UpgradeCancelled

_ESCAPE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
_CLI_BAR = re.compile(r'^(?P<detail>.*?)\s+[█▏▎▍▌▋▊▉][█▏▎▍▌▋▊▉ ]*\s+(?P<percent>\d{1,3})%(?:\s+(?P<tail>.*))?$')
_CLI_ZERO = re.compile(r'^(?P<detail>.*?) {10,}(?P<percent>0)%(?:\s+(?P<tail>.*))?$')
_CLI_SPEED = re.compile(r'^([0-9]+(?:[.,][0-9]+)?)\s*(B|kB|MB|GB|TB|байт|кБ|МБ|ГБ|ТБ)/[sс](?:\s|$)')
_SPEED_UNITS = {'B': 0, 'байт': 0, 'kB': 1, 'кБ': 1, 'MB': 2, 'МБ': 2, 'GB': 3, 'ГБ': 3, 'TB': 4, 'ТБ': 4}
_EXACT_REF = re.compile(r'(app|runtime)/[^/]+/[^/]+/[^/]+\Z')


def run_cli(process, watcher, phase=Phase.APPLYING):
    watcher.report_progress(Progress(phase, stop_mode=StopMode.AFTER_CURRENT))

    caption = ''

    def classify(line):
        nonlocal caption
        line = _ESCAPE.sub('', line)
        match = _CLI_BAR.fullmatch(line)
        if not match:
            blank = _CLI_ZERO.fullmatch(line)
            if blank and blank['detail'].strip() == caption:
                match = blank
        if not match or int(match['percent']) > 100:
            if line.endswith('…'):
                caption = line
            return False
        speed = _CLI_SPEED.match(match['tail'] or '')
        rate = round(float(speed[1].replace(',', '.')) * 1000 ** _SPEED_UNITS[speed[2]]) if speed else None
        watcher.report_progress(Progress(phase, detail=match['detail'].strip(), percent=int(match['percent']),
                                         bytes_per_second=rate, stop_mode=StopMode.AFTER_CURRENT))
        return True

    return ProcessHandler(watcher).handle_simple(process, output_filter=classify)


def run_user(scope, verb, refs, watcher, *, origin=None, commit=None, names=None):
    if scope != 'user' or (os.environ.get('SSH_CONNECTION') and os.environ.get('DISPLAY')):
        return None
    if not refs or not all(_EXACT_REF.fullmatch(ref or '') for ref in refs):
        return None
    if verb == 'install' and not origin:
        return None

    import gi
    gi.require_version('Flatpak', '1.0')
    from gi.repository import Flatpak, Gio, GLib

    cancellable = Gio.Cancellable()
    if watcher.should_stop():
        return False

    # Installation discovery and building the plan have no deployment effects.
    try:
        installation = Flatpak.Installation.new_user(cancellable)
        transaction = Flatpak.Transaction.new_for_installation(installation, cancellable)
        transaction.set_no_interaction(True)
        transaction.add_default_dependency_sources()
        if commit:
            transaction.set_disable_dependencies(True)
            transaction.set_disable_related(True)
        for ref in refs:
            if verb == 'install':
                transaction.add_install(origin, ref, None)
            elif verb == 'uninstall':
                transaction.add_uninstall(ref)
            else:
                transaction.add_update(ref, None, commit)
    except GLib.Error as error:
        logging.getLogger(__name__).debug('Flatpak transaction setup: %s', error)
        return None

    return _run(transaction, cancellable, GLib, verb, watcher, commit=commit, names=names)


def install_file(scope, path, watcher, tr):
    import gi
    gi.require_version('Flatpak', '1.0')
    from gi.repository import Flatpak, Gio, GLib

    cancellable = Gio.Cancellable()
    try:
        constructor = Flatpak.Installation.new_user if scope == 'user' else Flatpak.Installation.new_system
        installation = constructor(cancellable)
        transaction = Flatpak.Transaction.new_for_installation(installation, cancellable)
        transaction.add_default_dependency_sources()
        if path.suffix.casefold() == '.flatpakref':
            with path.open('rb') as stream:
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                watcher.print(tr['flatpak.file.invalid'])
                return False
            transaction.add_install_flatpakref(GLib.Bytes.new(data))
        else:
            transaction.add_install_bundle(Gio.File.new_for_path(str(path)), None)
    except (GLib.Error, OSError) as error:
        watcher.print(str(error))
        return False

    return _run(transaction, cancellable, GLib, 'install', watcher, tr=tr)


def _run(transaction, cancellable, GLib, verb, watcher, *, commit=None, names=None, tr=None):
    started = False
    needs_cli = False
    failed = False
    declined = False
    names = names or {}

    def confirm(title, body=None, components=None):
        nonlocal declined
        accepted = not declined and not watcher.should_stop() and watcher.request_confirmation(
            tr[title], body, components=components, confirmation_label=tr['proceed'].capitalize(),
            deny_label=tr['cancel'].capitalize(), window_cancel=True, min_width=460)
        declined = not accepted
        return accepted

    def fall_back(*args):
        nonlocal needs_cli
        needs_cli = True
        return False

    def choose_remote(tx, for_ref, runtime, remotes):
        if tr is None:
            fall_back()
            return -1
        options = [InputOption(remote, index) for index, remote in enumerate(remotes)]
        if not options:
            return -1
        chooser = SingleSelectComponent(SelectViewType.COMBO, '', options, options[0])
        body = tr['flatpak.file.runtime_remote'].format(escape(runtime), escape(for_ref))
        return chooser.get_selected() if confirm('flatpak.file.title', body, [chooser]) else -1

    def add_remote(tx, reason, ref, name, url):
        if tr is None:
            return fall_back()
        body = tr['flatpak.file.add_remote'].format(escape(name), escape(url), escape(ref or ''))
        return confirm('flatpak.file.title', body)

    def ready(tx):
        nonlocal needs_cli
        # The CLI owns remote selection, authentication and EOL rebase prompts.
        # Leave those to the native command before the first deployment starts.
        if any(op.get_requires_authentication() for op in tx.get_operations()):
            needs_cli = True
        return not needs_cli

    def review(tx):
        if not ready(tx) or declined:
            return False
        lines = [escape(op.get_ref()) for op in tx.get_operations()]
        return not lines or confirm('flatpak.file.plan', None, [TextComponent('<br>'.join(lines), word_wrap=True)])

    def on_operation(tx, operation, progress):
        nonlocal started
        started = True
        ref = operation.get_ref()
        label = names.get(ref, ref)
        phase = Phase.ROLLING_BACK if commit else Phase.APPLYING
        total = operation.get_download_size()
        metadata = operation.get_metadata()
        if metadata and metadata.has_group('Extra Data'):
            total = None
        progress.set_update_frequency(250)
        watcher.print(ref)
        last_time = monotonic()
        last_bytes = 0

        def changed(sample):
            nonlocal last_time, last_bytes
            now = monotonic()
            done = sample.get_bytes_transferred()
            speed = None
            if now > last_time and done > last_bytes:
                speed = (done - last_bytes) / (now - last_time)
            last_time, last_bytes = now, done
            watcher.report_progress(Progress(phase, label, sample.get_status() or '',
                                             None if sample.get_is_estimating() else sample.get_progress(),
                                             done if verb != 'uninstall' else None,
                                             total or None, speed, bool(total)))

        progress.connect('changed', changed)
        changed(progress)

    def operation_error(tx, operation, error, details):
        nonlocal failed
        watcher.print(f'{operation.get_ref()}: {error.message}')
        # libflatpak's introspection data on 1.12 labels this flag FATAL
        # despite the underlying C ABI name and meaning being NON_FATAL.
        non_fatal = bool((details or 0) & 1)
        failed |= not non_fatal
        # Continue independent operations, as flatpak update does.
        return verb == 'update' or non_fatal

    transaction.connect('add-new-remote', add_remote)
    transaction.connect('choose-remote-for-ref', choose_remote)
    transaction.connect('end-of-lifed-with-rebase', fall_back)
    transaction.connect('end-of-lifed', lambda tx, ref, reason, rebase: watcher.print(f'{ref}: {reason or rebase}'))
    transaction.connect('ready-pre-auth', ready)
    transaction.connect('ready', review if tr else ready)
    transaction.connect('basic-auth-start', fall_back)
    transaction.connect('webflow-start', fall_back)
    transaction.connect('new-operation', on_operation)
    transaction.connect('operation-error', operation_error)
    watcher.report_progress(Progress(Phase.PREPARING))

    finished = Event()

    def cancel_when_requested():
        while not finished.wait(.15):
            if watcher.should_stop():
                cancellable.cancel()
                return

    cancel = Thread(target=cancel_when_requested, daemon=True)
    cancel.start()
    try:
        success = transaction.run(cancellable)
    except GLib.Error as error:
        if tr and (declined or cancellable.is_cancelled()):
            raise UpgradeCancelled() from None
        if tr is None and needs_cli and not started and not cancellable.is_cancelled():
            return None
        if not cancellable.is_cancelled():
            watcher.print(error.message)
        return False
    finally:
        finished.set()
        cancel.join()
    if tr and (declined or cancellable.is_cancelled()):
        raise UpgradeCancelled()
    if tr is None and needs_cli and not started:
        return None
    watcher.report_progress(Progress(Phase.FINALIZING))
    return success and not failed
