import json
import logging
import os
import sqlite3
from pathlib import Path
from threading import Thread

from dylathleen.api.abstract.handler import TaskManager, ProcessWatcher
from dylathleen.api.paths import DESKTOP_ENTRIES_DIR
from dylathleen.gems.appimage import replacement, get_icon_path, INSTALLATION_DIR, SYMLINKS_DIR, util
from dylathleen.gems.appimage.model import AppImage
from dylathleen.gems.appimage.sources import write_json
from dylathleen.gems.appimage.transport import SourceError
from dylathleen.view.util.translation import I18n


class CatalogueUpdater(Thread):
    def __init__(self, index, adapter, i18n, logger, taskman, config_task):
        super().__init__(daemon=True)
        self.index = index
        self.adapter = adapter
        self.i18n = i18n
        self.logger = logger
        self.taskman = taskman
        self.config_task = config_task
        self.task_id = 'appim_catalogue'
        self.taskman.register_task(self.task_id, self.i18n['appimage.task.db_update'], get_icon_path())

    def run(self):
        try:
            self.config_task.join()
            config = self.config_task.config or {}
            try:
                expiration = max(0, int(config.get('database', {}).get('expiration', 360)))
            except (TypeError, ValueError, AttributeError):
                expiration = 360
            self.taskman.update_progress(self.task_id, 20, self.i18n['appimage.task.db_update.checking'])
            self.index.refresh(self.adapter, expiration * 60)
        except (SourceError, OSError, sqlite3.Error) as error:
            self.logger.warning('AppImage catalogue refresh failed: %s', error)
        finally:
            self.taskman.update_progress(self.task_id, 100, None)
            self.taskman.finish_task(self.task_id)


class SymlinksVerifier(Thread):

    def __init__(self, taskman: TaskManager, i18n: I18n, logger: logging.Logger):
        super(SymlinksVerifier, self).__init__(daemon=True)
        self.taskman = taskman
        self.i18n = i18n
        self.logger = logger
        self.task_id = 'appim_symlink_check'
        self.taskman.register_task(self.task_id, self.i18n['appimage.task.symlink_check'], get_icon_path())

    @staticmethod
    def create_symlink(app: AppImage, file_path: str, logger: logging.Logger, watcher: ProcessWatcher = None):
        logger.info("Creating a symlink for '{}'".format(app.name))
        names = (app.get_clean_name(), app.name.lower())
        possible_names = tuple(candidate for name in names if name and Path(name).name == name
                               and not name.startswith('.') and '\x00' not in name
                               for candidate in (name, f'{name}-appimage'))

        if os.path.exists(SYMLINKS_DIR) and not os.path.isdir(SYMLINKS_DIR):
            logger.warning("'{}' is not a directory. It will not be possible to create a symlink for '{}'".format(SYMLINKS_DIR, app.name))
            return

        available_system_dirs = (SYMLINKS_DIR, *(l for l in ('/usr/bin', '/usr/local/bin') if os.path.isdir(l)))

        # checking if the link already exists:

        available_name = None
        for name in possible_names:
            available_name = name
            for sysdir in available_system_dirs:
                if os.path.lexists('{}/{}'.format(sysdir, name)):
                    available_name = None
                    break

            if available_name:
                break

        if not available_name:
            msg = "It was not possible to create a symlink for '{}' because the names {} are already available on the system".format(app.name,
                                                                                                                                     possible_names)
            logger.warning(msg)
            if watcher:
                watcher.print('[warning] {}'.format(msg))
        else:
            try:
                Path(SYMLINKS_DIR).mkdir(parents=True, exist_ok=True)
            except Exception:
                logger.error("Could not create symlink directory '{}'".format(SYMLINKS_DIR))
                return

            symlink_path = '{}/{}'.format(SYMLINKS_DIR, available_name)

            try:
                os.symlink(src=file_path, dst=symlink_path)
                app.symlink = symlink_path

                msg = "symlink successfully created at {}".format(symlink_path)
                logger.info(msg)

                if watcher:
                    watcher.print(msg)
            except Exception:
                msg = "Could not create the symlink '{}'".format(symlink_path)
                logger.error(msg)

                if watcher:
                    watcher.print('[error] {}'.format(msg))

    def run(self):
        try:
            with replacement.installation_lock(INSTALLATION_DIR, DESKTOP_ENTRIES_DIR):
                self._verify()
        except OSError as error:
            self.logger.warning('Could not check AppImage links: %s', error)
        finally:
            self.taskman.update_progress(self.task_id, 100, '')
            self.taskman.finish_task(self.task_id)

    def _verify(self):
        for path in Path(INSTALLATION_DIR).glob('*/data.json'):
            if path.is_symlink() or path.parent.is_symlink() or path.parent.name.startswith('.'):
                continue
            try:
                data = json.loads(path.read_text())
                if not data.get('symlink') and isinstance(data.get('name'), str):
                    file_path = util.find_appimage_file(str(path.parent))
                    if file_path:
                        app = AppImage(**data, i18n=self.i18n)
                        self.create_symlink(app, file_path, self.logger)
                        if app.symlink:
                            write_json(path, {**data, 'symlink': app.symlink})
            except (OSError, ValueError, TypeError, AttributeError):
                self.logger.warning('Could not update the link for AppImage metadata %s', path)
