"""Editors bound to the existing settings components, including backend-owned forms."""
from PyQt5.QtCore import Qt, QSize, QRectF, QPointF, QUrl
from PyQt5.QtGui import QDesktopServices, QIcon, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import QCheckBox, QComboBox, QSpinBox, QLineEdit, QFileDialog, QPushButton, QWidget, \
    QVBoxLayout, QHBoxLayout, QSizePolicy, QScrollArea, QFrame, QLabel, QStyle, QStyleOptionSpinBox

from dylathleen.api.abstract.view import SingleSelectComponent, RangeInputComponent, TextInputComponent, \
    FileChooserComponent, FormComponent, PanelComponent, TextComponent
from dylathleen.commons.html import description_text
from dylathleen.view.qt.components import to_widget
from dylathleen.view.qt.inspector import ActionButton, WrappedLabel


INSTALL_GUIDES = {
    'debget': 'https://github.com/wimpysworld/deb-get#install',
    'bin': 'https://github.com/marcosnils/bin#installation',
    'flatpak': 'https://flatpak.org/setup/',
    'snap': 'https://snapcraft.io/docs/tutorials/install-the-daemon/',
}


class Switch(QCheckBox):
    """Retain Qt's checkbox semantics, tab focus and keyboard handling."""
    def sizeHint(self):
        h = max(20, self.fontMetrics().height())
        return QSize(2 * h + 8, h + 8)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        palette = self.palette()
        p.setPen(Qt.NoPen)
        outer = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        if self.isEnabled() and (self.hasFocus() or self.underMouse()):
            p.setPen(QPen(palette.link(), 1.5 if self.hasFocus() else 1))
            p.drawRoundedRect(outer, outer.height() / 2, outer.height() / 2)
            p.setPen(Qt.NoPen)
        track = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        radius = track.height() / 2
        p.setBrush(palette.link() if self.isChecked() and self.isEnabled() else palette.placeholderText())
        p.drawRoundedRect(track, radius, radius)
        x = track.right() - radius if self.isChecked() else track.left() + radius
        p.setBrush(palette.base())
        knob = radius - (2 if self.isDown() else 3)
        p.drawEllipse(QPointF(x, track.center().y()), knob, knob)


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


class NumberBox(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        # Keep Qt's native hit areas and step handling. Centre each chevron in its button.
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for control, flag, direction in ((QStyle.SC_SpinBoxUp, self.StepUpEnabled, -1),
                                         (QStyle.SC_SpinBoxDown, self.StepDownEnabled, 1)):
            rect = QRectF(self.style().subControlRect(QStyle.CC_SpinBox, option, control, self))
            center = rect.center()
            half = min(rect.width() / 4, rect.height() / 3)
            active = self.isEnabled() and option.stepEnabled & flag
            color = self.palette().text() if active else self.palette().placeholderText()
            if active and option.activeSubControls & control:
                color = self.palette().link()
            painter.setPen(QPen(color, max(1.5, half * 0.4), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline(QPolygonF([center + QPointF(x * half, y * direction * half * 0.42)
                                            for x, y in ((-1, -1), (0, 1), (1, -1))]))


class FontSize(NumberBox):
    def stepBy(self, steps):
        if self.value() == 0 and steps > 0:
            # Start at a usable size instead of changing the whole application to 1 pt.
            self.setValue(max(1, self.font().pointSize()))
        else:
            super().stepBy(steps)


def number(value, suffix='', low=0, high=2147483647, step=1, spin_type=NumberBox):
    spin = spin_type()
    spin.setKeyboardTracking(False)
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.unit = suffix.strip()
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
    def __init__(self, title, i18n, *, compact=False):
        super().__init__()
        self.compact = compact
        self.i18n = i18n
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName('form_body')
        self.rows = QVBoxLayout(body)
        self.rows.setContentsMargins(14, 12, 14, 12)
        self.rows.setSpacing(6 if compact else 10)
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

        self.install_guide(opt)

    def install_guide(self, option):
        url = INSTALL_GUIDES.get(option.value)
        if option.read_only and url:
            button = self.link(self.i18n['prefs.install_guide'].format(option.label),
                               lambda: QDesktopServices.openUrl(QUrl(url)))
            button.setObjectName('guide_' + option.value)
            button.setToolTip(url)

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
        padding = 4 if self.compact else 8
        layout.setContentsMargins(10, padding, 10, padding)
        if self.compact:
            layout.setSpacing(3)
        line = QHBoxLayout()
        caption = FormLabel(label, 'field')
        caption.setBuddy(editor)
        line.addWidget(caption, 1)
        layout.addLayout(line)
        if isinstance(editor, (Switch, QSpinBox)):
            line.addWidget(editor)
            if isinstance(editor, NumberBox) and editor.unit:
                unit = QLabel(editor.unit)
                unit.setBuddy(editor)
                line.addWidget(unit)
                if editor.specialValueText():
                    unit.setVisible(editor.value() != editor.minimum())
                    editor.valueChanged.connect(lambda value: unit.setVisible(value != editor.minimum()))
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
                if c.id == 'mthread_client' and len(c.options) == 1:
                    edit.setEnabled(False)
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
                    options = QFileDialog.DontUseNativeDialog | QFileDialog.ShowDirsOnly
                    selected = QFileDialog.getExistingDirectory(self, c.label, edit.text(), options=options)
                else:
                    extensions = ' '.join('*.' + ext for ext in sorted(c.allowed_extensions or ()))
                    selected = QFileDialog.getOpenFileName(self, c.label, edit.text(), extensions,
                                                           options=QFileDialog.DontUseNativeDialog)[0]
                if selected:
                    edit.setText(selected)

            self.field(c.id, c.label, c.tooltip, edit, edit.text, browse if file or getattr(c, 'directory', False) else None)
        else:
            self.rows.addWidget(to_widget(c, self.i18n))
