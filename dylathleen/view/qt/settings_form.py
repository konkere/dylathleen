"""Editors bound to the existing settings components, including backend-owned forms."""
from PyQt5.QtCore import Qt, QSize
from PyQt5.QtGui import QIcon, QPainter
from PyQt5.QtWidgets import QCheckBox, QComboBox, QSpinBox, QLineEdit, QFileDialog, QPushButton, QWidget, \
    QVBoxLayout, QHBoxLayout, QSizePolicy, QScrollArea, QFrame

from dylathleen.api.abstract.view import SingleSelectComponent, RangeInputComponent, TextInputComponent, \
    FileChooserComponent, FormComponent, PanelComponent, TextComponent
from dylathleen.commons.html import description_text
from dylathleen.view.qt.components import to_widget
from dylathleen.view.qt.inspector import ActionButton, WrappedLabel


class Switch(QCheckBox):
    """Retain Qt's checkbox semantics, tab focus and keyboard handling."""
    def sizeHint(self):
        h = max(20, self.fontMetrics().height())
        return QSize(2 * h + 4, h + 4)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(2, 2, -2, -2)
        h = r.height()
        palette = self.palette()
        p.setPen(palette.link().color() if self.hasFocus() or self.underMouse() else Qt.NoPen)
        if self.hasFocus():
            p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), h / 2, h / 2)
        p.setBrush(palette.link() if self.isChecked() and self.isEnabled() else palette.placeholderText())
        p.drawRoundedRect(r, h / 2, h / 2)
        p.setPen(Qt.NoPen)
        p.setBrush(palette.base())
        p.drawEllipse(r.right() - h + 4 if self.isChecked() else r.left() + 3, r.top() + 3, h - 6, h - 6)


def combo(options, current):
    box = QComboBox()
    box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    box.setFocusPolicy(Qt.StrongFocus)
    for label, value, tip in options:
        box.addItem(label, value)
        if tip:
            box.setItemData(box.count() - 1, tip, Qt.ToolTipRole)
        if value == current:
            box.setCurrentIndex(box.count() - 1)
    return box


class FontSize(QSpinBox):
    def stepBy(self, steps):
        if self.value() == 0 and steps > 0:
            # Start at a usable size instead of changing the whole application to 1 pt.
            self.setValue(max(1, self.font().pointSize()))
        else:
            super().stepBy(steps)


def number(value, suffix='', low=0, high=2147483647, step=1, spin_type=QSpinBox):
    spin = spin_type()
    spin.setKeyboardTracking(False)
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setSuffix(suffix)
    if value not in (None, ''):
        spin.setValue(int(value))
    else:
        spin.clear()
    return spin


class FormLabel(WrappedLabel):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Native QLabel hints can underestimate a QTextLayout after the scrollbar appears.
        self.setMinimumHeight(self.heightForWidth(self.width()))


class PageLink(ActionButton):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != self.width():
            self.setText(self.accessibleName())
            tooltip = self.toolTip()
            self.wrap_label(self.width())
            self.setToolTip(tooltip)


class FormPage(QScrollArea):
    def __init__(self, title, i18n):
        super().__init__()
        self.i18n = i18n
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName('form_body')
        self.rows = QVBoxLayout(body)
        self.rows.setContentsMargins(14, 12, 14, 12)
        self.rows.setSpacing(10)
        self.rows.setAlignment(Qt.AlignTop)
        self.setWidget(body)
        self.rows.addWidget(FormLabel(title, 'heading'))
        self.values = []
        self.fields = []

    def link(self, label, callback, icon=None):
        button = PageLink('', label, tooltip=label)
        button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        button.setProperty('page_link', True)
        button.setCursor(Qt.PointingHandCursor)
        if icon:
            button.setIcon(QIcon(icon))
        button.clicked.connect(callback)
        self.rows.addWidget(button)
        return button

    def toggle_option(self, component, opt):
        switch = Switch()
        switch.setChecked(opt in component.values)
        switch.setEnabled(not opt.read_only)
        switch.toggled.connect(lambda checked: component.values.add(opt) if checked else component.values.discard(opt))
        tip = opt.tooltip
        if opt.read_only:
            tip = self.i18n['prefs.unavailable'] + ' — ' + (tip or opt.label)
        self.field('enable_' + opt.value, opt.label, tip, switch, switch.isChecked)

    def group(self, text):
        self.rows.addWidget(FormLabel(text, 'group'))

    def field(self, key, label, tip, editor, read, browse=None):
        editor.setObjectName(key or '')
        editor.setAccessibleName(label)
        editor.setToolTip(tip or label)
        self.values.append((read, read()))
        row = QWidget()
        row.setObjectName('preference')
        layout = QVBoxLayout(row)
        layout.setContentsMargins(10, 8, 10, 8)
        line = QHBoxLayout()
        caption = FormLabel(label, 'field')
        caption.setBuddy(editor)
        line.addWidget(caption, 1)
        layout.addLayout(line)
        if isinstance(editor, (Switch, QSpinBox)):
            line.addWidget(editor)
        else:
            controls = QHBoxLayout()
            controls.addWidget(editor, 1)
            if browse:
                button = QPushButton(self.i18n['prefs.browse'])
                button.clicked.connect(browse)
                controls.addWidget(button)
            layout.addLayout(controls)
        if tip:
            layout.addWidget(FormLabel(description_text(tip), 'hint'))
        self.rows.addWidget(row)
        self.fields.append((label, tip, editor))

    def changed(self):
        return any(read() != initial for read, initial in self.values)

    def add_component(self, c):
        if isinstance(c, (FormComponent, PanelComponent)):
            if getattr(c, 'label', None):
                self.group(c.label)
            for child in c.components:
                self.add_component(child)
        elif isinstance(c, TextComponent):
            self.rows.addWidget(FormLabel(description_text(c.value), 'hint'))
        elif isinstance(c, SingleSelectComponent):
            if len(c.options) == 2 and all(type(o.value) is bool for o in c.options):
                edit = Switch()
                edit.setChecked(c.get_selected())
                edit.toggled.connect(lambda on: setattr(c, 'value', next(o for o in c.options if o.value == on)))
            else:
                edit = combo([(o.label, o.value, o.tooltip) for o in c.options], c.get_selected())
                edit.currentIndexChanged.connect(lambda index: setattr(c, 'value', c.options[index]))
            self.field(c.id, c.label, c.tooltip, edit, c.get_selected)
        elif isinstance(c, RangeInputComponent):
            edit = number(c.value, ' %', c.min, c.max, c.step)
            edit.valueChanged.connect(lambda value: setattr(c, 'value', value))
            self.field(c.id, c.label.removesuffix(' (%)'), c.tooltip, edit, edit.value)
        elif isinstance(c, TextInputComponent) and c.only_int:
            unit = {'data_exp': 'sec', 'icon_exp': 'sec', 'updates_interval': 'min', 'table_max': 'rows'}.get(c.id)
            edit = number(c.value, ' ' + self.i18n['prefs.' + unit] if unit else '')
            edit.setReadOnly(c.read_only)
            edit.setEnabled(not c.read_only)
            edit.valueChanged.connect(lambda value: c.set_value(str(value)))
            self.field(c.id, c.label, c.tooltip, edit, edit.value)
        elif isinstance(c, (TextInputComponent, FileChooserComponent)):
            file = isinstance(c, FileChooserComponent)
            edit = QLineEdit((c.file_path if file else c.value) or '')
            edit.setReadOnly(getattr(c, 'read_only', False))
            edit.textChanged.connect(c.set_file_path if file else c.set_value)

            def browse():
                if not file or c.directory:
                    selected = QFileDialog.getExistingDirectory(self, c.label, edit.text())
                else:
                    extensions = ' '.join('*.' + ext for ext in sorted(c.allowed_extensions or ()))
                    selected = QFileDialog.getOpenFileName(self, c.label, edit.text(), extensions)[0]
                if selected:
                    edit.setText(selected)

            self.field(c.id, c.label, c.tooltip, edit, edit.text, browse if file or getattr(c, 'directory', False) else None)
        else:
            self.rows.addWidget(to_widget(c, self.i18n))
