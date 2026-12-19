from html import escape

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from dylathleen import ROOT_DIR
from dylathleen.context import generate_i18n
from dylathleen.view.core.gems import SUPPORTED
from dylathleen.view.core.profile import get_profile
from dylathleen.view.qt.pages import WorkspacePage
from dylathleen.view.qt.qt_utils import dialog_body, fit_dialog
from dylathleen.view.util import resource

PROJECT_URL = 'https://github.com/konkere/dylathleen'
LICENSE_URL = PROJECT_URL + '/blob/main/LICENSE'


class AboutLabel(QLabel):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.hasHeightForWidth():
            self.setMinimumHeight(self.heightForWidth(self.width()))


class AboutContent(QWidget):
    """The main workspace and the standalone tray share the same information."""
    def __init__(self, app_config):
        super().__init__()
        self.setObjectName('about_content')
        i18n = generate_i18n(app_config, resource.get_path('locale/about'))
        profile = get_profile()
        self.title = i18n['about.title'].capitalize()
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(12, 16, 12, 16)
        layout.addStretch()

        def label(name, text, url=None):
            item = AboutLabel()
            item.setObjectName(name)
            item.setAlignment(Qt.AlignCenter)
            item.setWordWrap(True)
            if url:
                item.setTextFormat(Qt.RichText)
                item.setTextInteractionFlags(Qt.TextBrowserInteraction)
                item.setOpenExternalLinks(True)
                item.setText(f'<a href="{url}">{escape(text)}</a>')
            else:
                item.setTextFormat(Qt.PlainText)
                item.setText(text)
            layout.addWidget(item)
            return item

        logo = label('logo', '')
        logo.setPixmap(QIcon(resource.get_path('img/logo.svg')).pixmap(64, 64))
        label('app_name', profile.title)
        label('app_version', i18n['about.version'].lower() + ' ' + profile.version)
        label('app_description', 'A harbor for Linux applications.')

        gems = QHBoxLayout()
        gems.addStretch()
        for name in sorted(SUPPORTED):
            icon = QLabel()
            icon.setObjectName('gem_logo')
            icon.setAccessibleName(name)
            icon.setToolTip(name)
            icon.setPixmap(QIcon(f'{ROOT_DIR}/gems/{name}/resources/img/{name}.svg').pixmap(32, 32))
            gems.addWidget(icon)
        gems.addStretch()
        layout.addLayout(gems)

        layout.addSpacing(8)
        label('app_more_information', i18n['about.info.link'])
        label('project_link', PROJECT_URL, PROJECT_URL)
        label('app_license', i18n['about.info.license'], LICENSE_URL)
        for topic in ('trouble', 'rate'):
            layout.addSpacing(8)
            label(f'app_{topic}_question', i18n[f'about.info.{topic}.question'])
            label(f'app_{topic}_answer', i18n[f'about.info.{topic}.answer'])
        layout.addStretch()


class AboutPage(WorkspacePage):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName('about_page')
        layout = QVBoxLayout(self)
        content = AboutContent(window.config)
        self.scroll = QScrollArea()
        self.scroll.setAccessibleName(content.title)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(content)
        layout.addWidget(self.scroll)
        back = QPushButton('‹  ' + window.i18n['actions.applications'])
        back.clicked.connect(self.back)
        layout.addWidget(back)
        self.setFocusProxy(back)


class AboutDialog(QDialog):
    """The tray can run without a main window."""
    def __init__(self, app_config: dict):
        super().__init__()
        content = AboutContent(app_config)
        self.setWindowTitle(f'{content.title} ({get_profile().title})')
        QVBoxLayout(self)
        scroll = dialog_body(self, content)
        fit_dialog(self, scroll)
        self.setFixedSize(self.size())

    def closeEvent(self, event):
        event.ignore()
        self.hide()
