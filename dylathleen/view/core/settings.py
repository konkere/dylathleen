from html import escape
import time
import traceback
from math import floor
from subprocess import SubprocessError
from threading import Thread
from typing import List, Tuple, Optional, Dict, Type, Iterable

from dylathleen import ROOT_DIR
from dylathleen.api.abstract.context import ApplicationContext
from dylathleen.api.abstract.controller import SoftwareManager, SettingsController, SettingsView
from dylathleen.api.abstract.view import TabComponent, InputOption, TextComponent, MultipleSelectComponent, \
    PanelComponent, FormComponent, TabGroupComponent, SingleSelectComponent, SelectViewType, TextInputComponent, \
    FileChooserComponent, RangeInputComponent, ViewComponentAlignment
from dylathleen.commons import harbor, harbor_move
from dylathleen.commons.update_schedule import system_minutes, valid_minutes
from dylathleen.daemon.client import configure_timer
from dylathleen.commons.view_utils import new_select
from dylathleen.view.core.config import CoreConfigManager
from dylathleen.view.core.downloader import AdaptableFileDownloader
from dylathleen.view.core.profile import get_profile
from dylathleen.view.util import translation


def backend_key(manager):
    return manager.__module__.split('.')[-2]


def backend_name(key, i18n):
    return i18n.get(f'gem.{key}.label', key.capitalize())


def backend_icon(key):
    return f'{ROOT_DIR}/gems/{key}/resources/img/{key}.svg'


class InterfacePanel(PanelComponent):
    def __init__(self, form, ui):
        super().__init__([form], id_='interface')
        self.appearance = {key: ui.get(key) for key in ('theme', 'font_family', 'font_style', 'font_size')}


class GenericSettingsManager(SettingsController):

    def __init__(self, context: ApplicationContext, managers: List[SoftwareManager],
                 working_managers: List[SoftwareManager], configman: CoreConfigManager):
        self.context = context
        self.i18n = context.i18n
        self.managers = managers
        self.working_managers = working_managers
        self.logger = context.logger
        self.file_downloader = self.context.file_downloader
        self.configman = configman
        self.preview = get_profile().preview
        self._settings_views: Optional[Dict[Type, List[SettingsView]]] = None

    def get_settings(self) -> TabGroupComponent:
        tabs = list()

        gem_opts, def_gem_opts, gem_tabs = [], set(), []

        self._settings_views = dict()

        for man in self.managers:
            can_work, reason_not_work = man.can_work()
            modname = backend_key(man)

            man_settings = man.get_settings() if can_work else None
            if man_settings:
                for view in man_settings:
                    icon_path = view.icon_path

                    if not icon_path:
                        icon_path = backend_icon(modname)

                    tab_name = view.label if view.label else backend_name(modname, self.i18n)
                    gem_tabs.append(TabComponent(label=tab_name, content=view.component, icon_path=icon_path,
                                                 id_=f'backend.{modname}.{len(gem_tabs)}'))

                    views = self._settings_views.get(man.__class__, list())
                    self._settings_views[man.__class__] = views
                    views.append(view)

            help_tip = reason_not_work if not can_work and reason_not_work else self.i18n.get(f'gem.{modname}.info')
            opt = InputOption(label=backend_name(modname, self.i18n),
                              tooltip=help_tip,
                              value=modname,
                              icon_path=backend_icon(modname),
                              read_only=not can_work,
                              extra_properties={'warning': 'true'} if not can_work else None)
            gem_opts.append(opt)

            if man.is_enabled():
                def_gem_opts.add(opt)

        core_config = self.configman.get_config()

        if gem_opts:
            type_help = TextComponent(html=self.i18n['core.config.types.tip'])
            gem_opts.sort(key=lambda o: o.label.casefold())
            gem_selector = MultipleSelectComponent(label=None,
                                                   tooltip=None,
                                                   options=gem_opts,
                                                   max_width=floor(self.context.screen_width * 0.22),
                                                   default_options=def_gem_opts,
                                                   id_="gems")
            tabs.append(TabComponent(label=self.i18n['core.config.tab.types'],
                                     content=PanelComponent([type_help, FormComponent([gem_selector], spaces=False)]),
                                     id_='core.types'))

        tabs.append(self._gen_general_settings(core_config))
        tabs.append(self._gen_interface_settings(core_config))
        if not self.preview:
            tabs.append(self._gen_tray_settings(core_config))
        tabs.append(self._gen_adv_settings(core_config))

        for tab in gem_tabs:
            tabs.append(tab)

        return TabGroupComponent(tabs)

    def _gen_adv_settings(self, core_config: dict) -> TabComponent:

        input_data_exp = TextInputComponent(label=self.i18n['core.config.mem_cache.data_exp'],
                                            tooltip=self.i18n['core.config.mem_cache.data_exp.tip'],
                                            value=str(core_config['memory_cache']['data_expiration']),
                                            only_int=True,
                                            id_="data_exp")

        input_icon_exp = TextInputComponent(label=self.i18n['core.config.mem_cache.icon_exp'],
                                            tooltip=self.i18n['core.config.mem_cache.icon_exp.tip'],
                                            value=str(core_config['memory_cache']['icon_expiration']),
                                            only_int=True,
                                            id_="icon_exp")

        select_trim = new_select(label=self.i18n['core.config.trim.after_upgrade'],
                                 tip=self.i18n['core.config.trim.after_upgrade.tip'],
                                 value=core_config['disk']['trim']['after_upgrade'],
                                 opts=[(self.i18n['yes'].capitalize(), True, None),
                                       (self.i18n['no'].capitalize(), False, None),
                                       (self.i18n['ask'].capitalize(), None, None)],
                                 id_='trim_after_upgrade')

        select_dep_check = self._gen_bool_component(label=self.i18n['core.config.system.dep_checking'],
                                                    tooltip=self.i18n['core.config.system.dep_checking.tip'],
                                                    value=core_config['system']['single_dependency_checking'],
                                                    id_='dep_check')

        select_check_ssl = self._gen_bool_component(label=self.i18n['core.config.download.check_ssl'],
                                                    tooltip=self.i18n['core.config.download.check_ssl.tip'],
                                                    value=core_config['download']['check_ssl'],
                                                    id_='download.check_ssl')

        select_dmthread = self._gen_bool_component(label=self.i18n['core.config.download.multithreaded'],
                                                   tooltip=self.i18n['core.config.download.multithreaded.tip'],
                                                   id_="down_mthread",
                                                   value=core_config['download']['multithreaded'])

        select_mthread_client = self._gen_multithread_client_select(core_config)

        inputs = [select_dmthread, select_mthread_client, select_check_ssl, select_trim, select_dep_check,
                  input_data_exp, input_icon_exp]
        panel = PanelComponent([FormComponent(inputs, spaces=False)], id_='advanced')
        return TabComponent(self.i18n['core.config.tab.advanced'].capitalize(), panel, None, 'core.adv')

    def _gen_multithread_client_select(self, core_config: dict) -> SingleSelectComponent:
        available_mthread_clients = [*self.file_downloader.list_available_multithreaded_clients()]
        available_mthread_clients.sort()

        default_i18n_key = 'default' if available_mthread_clients else 'core.config.download.multithreaded_client.none'
        mthread_client_opts = [(self.i18n[default_i18n_key].capitalize(), None, None)]

        for client in available_mthread_clients:
            mthread_client_opts.append((client, client, None))

        current_mthread_client = core_config['download']['multithreaded_client']

        if current_mthread_client not in available_mthread_clients:
            current_mthread_client = None

        return new_select(label=self.i18n['core.config.download.multithreaded_client'],
                          tip=self.i18n['core.config.download.multithreaded_client.tip'],
                          id_="mthread_client",
                          opts=mthread_client_opts,
                          value=current_mthread_client)

    def _gen_tray_settings(self, core_config: dict) -> TabComponent:
        allowed_exts = {'png', 'svg', 'jpg', 'jpeg', 'ico', 'xpm'}
        de_path = str(core_config['ui']['tray']['default_icon']) if core_config['ui']['tray']['default_icon'] else None
        select_def_icon = FileChooserComponent(id_='def_icon',
                                               label=self.i18n["core.config.ui.tray.default_icon"],
                                               tooltip=self.i18n["core.config.ui.tray.default_icon.tip"],
                                               file_path=de_path,
                                               allowed_extensions=allowed_exts)

        up_path = str(core_config['ui']['tray']['updates_icon']) if core_config['ui']['tray']['updates_icon'] else None
        select_up_icon = FileChooserComponent(id_='up_icon',
                                              label=self.i18n["core.config.ui.tray.updates_icon"],
                                              tooltip=self.i18n["core.config.ui.tray.updates_icon.tip"],
                                              file_path=up_path,
                                              allowed_extensions=allowed_exts)

        prefs = core_config['background']
        toggles = [self._gen_bool_component(self.i18n['prefs.session.' + key], None, prefs[key], 'session_' + key)
                   for key in ('tray', 'icons')]
        policy = new_select(label=self.i18n['prefs.session.updates'], tip=None, id_='session_updates',
                            opts=[(self.i18n['prefs.session.legacy'], 'legacy', None),
                                  (self.i18n['prefs.session.login'], True, None),
                                  (self.i18n['no'], False, None)], value=prefs['updates'])
        sub_comps = [FormComponent([select_def_icon, select_up_icon, *toggles, policy], spaces=False)]
        return TabComponent(self.i18n['core.config.tab.tray'].capitalize(),
                            PanelComponent(sub_comps, id_='tray'), None, 'core.tray')

    def _gen_interface_settings(self, core_config: dict) -> TabComponent:
        select_hdpi = self._gen_bool_component(label=self.i18n['core.config.ui.hdpi'],
                                               tooltip=self.i18n['core.config.ui.hdpi.tip'],
                                               value=bool(core_config['ui']['hdpi']),
                                               id_='hdpi')

        scale_tip = self.i18n['core.config.ui.auto_scale.tip'].format('QT_AUTO_SCREEN_SCALE_FACTOR')
        select_ascale = self._gen_bool_component(label=self.i18n['core.config.ui.auto_scale'],
                                                 tooltip=scale_tip,
                                                 value=bool(core_config['ui']['auto_scale']),
                                                 id_='auto_scale')

        try:
            scale = float(core_config['ui']['scale_factor'])

            if scale < 1.0:
                scale = 1.0
        except ValueError:
            scale = 1.0

        select_scale = RangeInputComponent(id_="scalef", label=self.i18n['core.config.ui.scale_factor'] + ' (%)',
                                           tooltip=self.i18n['core.config.ui.scale_factor.tip'],
                                           min_value=100, max_value=400, step_value=5, value=int(scale * 100))

        input_maxd = TextInputComponent(label=self.i18n['core.config.ui.max_displayed'],
                                        tooltip=self.i18n['core.config.ui.max_displayed.tip'],
                                        only_int=True,
                                        id_="table_max",
                                        value=str(core_config['ui']['table']['max_displayed']))

        select_dicons = self._gen_bool_component(label=self.i18n['core.config.download.icons'],
                                                 tooltip=self.i18n['core.config.download.icons.tip'],
                                                 id_="down_icons",
                                                 value=core_config['download']['icons'])

        sub_comps = [FormComponent([select_hdpi, select_ascale, select_scale,
                                    select_dicons, input_maxd], spaces=False)]

        return TabComponent(self.i18n['core.config.tab.ui'].capitalize(),
                            InterfacePanel(sub_comps[0], core_config['ui']), None, 'core.ui')

    def _gen_general_settings(self, core_config: dict) -> TabComponent:
        locale_opts = []
        for key in translation.get_available_keys():
            label = self.i18n[f'locale.{key}'].capitalize()
            if key not in ('en', 'ru'):
                label = self.i18n['locale.unreviewed'].format(language=label)
            locale_opts.append(InputOption(label=label, value=key))

        current_locale = None

        if core_config['locale']:
            current_locale = [loc for loc in locale_opts if loc.value == core_config['locale']]

        if not current_locale:
            if self.i18n.current_key:
                current_locale = [loc for loc in locale_opts if loc.value == self.i18n.current_key]

            if not current_locale:
                current_locale = [loc for loc in locale_opts if loc.value == self.i18n.default_key]

        current_locale = current_locale[0] if current_locale else None

        sel_locale = SingleSelectComponent(label=self.i18n['core.config.locale.label'],
                                           options=locale_opts,
                                           default_option=current_locale,
                                           type_=SelectViewType.COMBO,
                                           alignment=ViewComponentAlignment.CENTER,
                                           id_='locale')

        sel_store_pwd = self._gen_bool_component(label=self.i18n['core.config.store_password'],
                                                 tooltip=self.i18n['core.config.store_password.tip'],
                                                 id_="store_pwd",
                                                 value=bool(core_config['store_root_password']))

        notify_tip = self.i18n['core.config.system.notifications.tip']
        sel_sys_notify = self._gen_bool_component(label=self.i18n['core.config.system.notifications'],
                                                  tooltip=notify_tip,
                                                  value=bool(core_config['system']['notifications']),
                                                  id_="sys_notify")

        sel_load_apps = self._gen_bool_component(label=self.i18n['core.config.boot.load_apps'],
                                                 tooltip=self.i18n['core.config.boot.load_apps.tip'],
                                                 value=bool(core_config['boot']['load_apps']),
                                                 id_='boot.load_apps')

        system_interval = None
        try:
            system_interval = system_minutes()
            if system_interval is None:
                interval_config = CoreConfigManager(stable=True) if self.preview else self.configman
                value = str(interval_config.local_update_interval())
            else:
                value = str(system_interval)
        except (OSError, SubprocessError):
            self.logger.warning('Could not read the system update interval', exc_info=True)
            value = ''
        self._shown_update_interval = value
        interval_tip = 'core.config.updates.interval.shared' if self.preview else 'core.config.updates.interval.tip'
        interval = TextInputComponent(label=self.i18n['core.config.updates.interval'],
                                      tooltip=self.i18n[interval_tip],
                                      read_only=self.preview and system_interval is None,
                                      only_int=True, id_='updates_interval',
                                      value=value)
        inputs = [sel_locale, sel_store_pwd, sel_sys_notify, sel_load_apps, interval]
        if not self.preview:
            self._shown_harbor = harbor.root(core_config)
            inputs.append(TextInputComponent(label=self.i18n['core.config.harbor'], value=str(self._shown_harbor),
                                             tooltip=self.i18n['core.config.harbor.tip'], id_='harbor', directory=True))
        panel = PanelComponent([FormComponent(inputs, spaces=False)], id_='general')
        return TabComponent(self.i18n['core.config.tab.general'].capitalize(), panel, None, 'core.gen')

    def _gen_bool_component(self, label: str, tooltip: Optional[str], value: bool, id_: str) -> SingleSelectComponent:

        opts = [InputOption(label=self.i18n['yes'].capitalize(), value=True),
                InputOption(label=self.i18n['no'].capitalize(), value=False)]

        return SingleSelectComponent(label=label,
                                     options=opts,
                                     default_option=[o for o in opts if o.value == value][0],
                                     type_=SelectViewType.RADIO,
                                     tooltip=tooltip,
                                     max_per_line=len(opts),
                                     id_=id_)

    def _save_settings(self, general: PanelComponent,
                       advanced: PanelComponent,
                       ui: PanelComponent,
                       tray: Optional[PanelComponent],
                       gems_panel: Optional[PanelComponent]) -> Tuple[bool, Optional[List[str]]]:
        core_config = self.configman.get_config()

        # general
        gen_form = general.get_component_by_idx(0, FormComponent)
        try:
            system_interval = system_minutes()
        except (OSError, SubprocessError) as error:
            return False, [escape(str(error))]
        interval = system_interval
        if not self.preview or system_interval is not None:
            try:
                interval = gen_form.get_component('updates_interval', TextInputComponent).get_int_value()
            except ValueError:
                interval = None
            if not valid_minutes(interval):
                return False, [self.i18n['core.config.updates.interval.invalid']]
            actual_interval = self.configman.local_update_interval() if system_interval is None else system_interval
            if str(interval) == self._shown_update_interval:
                interval = actual_interval
            elif interval != actual_interval and str(actual_interval) != self._shown_update_interval:
                return False, [self.i18n['core.config.updates.interval.changed']]
            if system_interval is None:
                core_config['updates']['periodic_interval'] = interval

        locale = gen_form.get_component('locale', SingleSelectComponent).get_selected()

        if locale != self.i18n.current_key:
            core_config['locale'] = locale

        notifications = gen_form.get_component('sys_notify', SingleSelectComponent).get_selected()
        core_config['system']['notifications'] = notifications

        store_root_pwd = gen_form.get_component('store_pwd', SingleSelectComponent).get_selected()
        core_config['store_root_password'] = store_root_pwd

        load_apps = gen_form.get_component('boot.load_apps', SingleSelectComponent).get_selected()
        core_config['boot']['load_apps'] = load_apps

        # advanced
        adv_form = advanced.get_component_by_idx(0, FormComponent)

        download_mthreaded = adv_form.get_component('down_mthread', SingleSelectComponent).get_selected()
        core_config['download']['multithreaded'] = download_mthreaded

        mthread_client = adv_form.get_component('mthread_client', SingleSelectComponent).get_selected()
        core_config['download']['multithreaded_client'] = mthread_client

        check_ssl = adv_form.get_component('download.check_ssl', SingleSelectComponent).get_selected()
        core_config['download']['check_ssl'] = check_ssl

        if isinstance(self.file_downloader, AdaptableFileDownloader):
            self.file_downloader.multithread_client = mthread_client
            self.file_downloader.multithread_enabled = download_mthreaded
            self.file_downloader.check_ssl = check_ssl

        single_dep_check = adv_form.get_component('dep_check', SingleSelectComponent).get_selected()
        core_config['system']['single_dependency_checking'] = single_dep_check

        data_exp = adv_form.get_component('data_exp', TextInputComponent).get_int_value()
        core_config['memory_cache']['data_expiration'] = data_exp

        icon_exp = adv_form.get_component('icon_exp', TextInputComponent).get_int_value()
        core_config['memory_cache']['icon_expiration'] = icon_exp

        trim_after_upgrade = adv_form.get_component('trim_after_upgrade', SingleSelectComponent).get_selected()
        core_config['disk']['trim']['after_upgrade'] = trim_after_upgrade

        # tray
        if tray is not None:
            tray_form = tray.get_component_by_idx(0, FormComponent)
            for key in ('tray', 'icons', 'updates'):
                core_config['background'][key] = tray_form.get_component('session_' + key, SingleSelectComponent).get_selected()
            def_icon_path = tray_form.get_component('def_icon', FileChooserComponent).file_path
            core_config['ui']['tray']['default_icon'] = def_icon_path or None
            up_icon_path = tray_form.get_component('up_icon', FileChooserComponent).file_path
            core_config['ui']['tray']['updates_icon'] = up_icon_path or None

        # ui
        ui_form = ui.get_component_by_idx(0, FormComponent)

        core_config['download']['icons'] = ui_form.get_component('down_icons', SingleSelectComponent).get_selected()
        core_config['ui']['hdpi'] = ui_form.get_component('hdpi', SingleSelectComponent).get_selected()

        core_config['ui'].update(ui.appearance)
        core_config['ui']['auto_scale'] = ui_form.get_component('auto_scale', SingleSelectComponent).get_selected()

        core_config['ui']['scale_factor'] = ui_form.get_component('scalef').value / 100

        table_max = ui_form.get_component('table_max', TextInputComponent).get_int_value()
        core_config['ui']['table']['max_displayed'] = table_max

        # gems
        if gems_panel is not None:
            checked_gems = gems_panel.components[1].get_component('gems', MultipleSelectComponent).get_selected_values()

            defaults = {backend_key(man) for man in self.managers if man.is_default_enabled()}
            if core_config['gems'] is not None or set(checked_gems) != defaults:
                core_config['gems'] = sorted(checked_gems)

        remaining = None
        try:
            if self.preview:
                self.configman.save_config(core_config)
            else:
                value = gen_form.get_component('harbor', TextInputComponent).get_value()
                try:
                    remaining = harbor_move.save(self.configman, core_config, self._shown_harbor, value)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
                    self.logger.warning('Failed to save Harbor', exc_info=True)
                    return False, [self.i18n['core.config.harbor.error'], escape(str(error))]
            if system_interval is not None and interval != system_interval:
                configure_timer(interval)
            if gems_panel is not None:
                for man in self.managers:
                    man.set_enabled(backend_key(man) in checked_gems)
            if remaining:
                return True, [self.i18n['core.config.harbor.nonempty'].format(escape(str(remaining)))]
            return True, None
        except Exception as error:
            return False, [escape(str(error))]

    def _save_views(self, views: Iterable[SettingsView], success_list: List[bool], warnings: List[str], watcher):
        success = False

        for view in views:
            try:
                res = view.save(watcher)

                if res:
                    success, errors = res[0], res[1]

                    if errors:
                        warnings.extend(errors)
            except Exception:
                self.logger.error(f"An exception happened while {view.controller.__class__.__name__}"
                                  f" was trying to save settings")
                traceback.print_exc()
            finally:
                success_list.append(success)

    def _save_core_settings(self, tabs: TabGroupComponent, success_list: List[bool], warnings: List[str]):
        success = False

        try:
            types = tabs.get_tab('core.types')
            success, errors = self._save_settings(general=tabs.get_tab('core.gen').get_content(PanelComponent),
                                                  advanced=tabs.get_tab('core.adv').get_content(PanelComponent),
                                                  tray=None if self.preview else tabs.get_tab('core.tray').get_content(PanelComponent),
                                                  ui=tabs.get_tab('core.ui').get_content(PanelComponent),
                                                  gems_panel=types.get_content() if types else None)
            if errors:
                warnings.extend(errors)

        except Exception:
            self.logger.error("An exception happened while saving the core settings")
            traceback.print_exc()
        finally:
            success_list.append(success)

    def save_settings(self, component: TabGroupComponent, watcher=None) -> Tuple[bool, Optional[List[str]]]:
        ti = time.time()
        save_threads, warnings, success_list = [], [], []

        # A backend may relocate a launcher that still refers to the previous Harbor.
        self._save_core_settings(component, success_list, warnings)
        if not all(success_list):
            return False, warnings

        if self._settings_views:

            for views in self._settings_views.values():
                save_view = Thread(target=self._save_views, args=(views, success_list, warnings, watcher), daemon=True)
                save_view.start()
                save_threads.append(save_view)

        for t in save_threads:
            t.join()

        success = all(success_list)
        tf = time.time()
        self.logger.info(f"Saving all settings took {tf - ti:.8f} seconds")
        return success, warnings
