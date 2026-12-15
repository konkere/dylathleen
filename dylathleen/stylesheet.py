"""The only themes supported by the desktop UI. No theme files from the profile."""
from dylathleen.view.util import resource

DEFAULT_THEME = 'workspace-light'
LEGACY_THEMES = {
    'light': DEFAULT_THEME,
    'dark': 'workspace-dark',
    'darcula': 'workspace-dark',  # historical JetBrains theme
    'knight': 'workspace-dark',
    'sublime': 'workspace-dark',
    'dracula': 'workspace-dracula',
}

LIGHT = dict(
    backends=dict(flatpak='#215eb7', snap='#117457', AppImage='#9a5004', debget='#ad3368', bin='#7046ae'),
    background='#f4f6f8', surface='#ffffff', soft='#edf1f6', line='#cdd6e2',
    text='#192b42', muted='#52647a', disabled='#687789', accent='#155ec0',
    primary='#185fbf', primary_text='#ffffff', selected='#dbeaff', stripe='#f8fafd',
    hover='#e6effc', green='#14704d', warning='#91520b', red='#b43340', info='#006c90',
    check='check-white',
)
DARK = dict(
    backends=dict(flatpak='#89bcff', snap='#74dfbc', AppImage='#ffbf73', debget='#ffa2c1', bin='#cdabff'),
    background='#242a32', surface='#2c343f', soft='#222934', line='#465365',
    text='#edf2fa', muted='#b4c1d3', disabled='#96a6b9', accent='#87baff',
    primary='#336bc0', primary_text='#ffffff', selected='#304e75', stripe='#29313c',
    hover='#35465e', green='#77dbad', warning='#ffca76', red='#ff969d', info='#78d9ff',
    check='check-white',
)
# Dracula's canonical hues, with intermediate surfaces for the desktop UI.
DRACULA = dict(
    backends=dict(flatpak='#8be9fd', snap='#50fa7b', AppImage='#ffb86c', debget='#ff79c6', bin='#bd93f9'),
    background='#21222c', surface='#282a36', soft='#242631', line='#44475a',
    text='#f8f8f2', muted='#c2c5da', disabled='#a0a5c0', accent='#bd93f9',
    primary='#bd93f9', primary_text='#282a36', selected='#44475a', stripe='#2d2f3e',
    hover='#383b50', green='#50fa7b', warning='#f1fa8c', red='#ff5555', info='#8be9fd',
    check='check-dark',
)

WORKSPACE_PALETTES = {'workspace-light': LIGHT, 'workspace-dark': DARK, 'workspace-dracula': DRACULA}
for colors in WORKSPACE_PALETTES.values():
    colors.update(current=colors['green'], uncertain=colors['warning'], outdated=colors['red'])


def workspace_theme_key(value):
    """Recognize only known identifiers and exact former bundled paths, never inspect a file."""
    if not isinstance(value, str):
        return DEFAULT_THEME
    key = value.strip()
    if '/' in key:
        for name in (*WORKSPACE_PALETTES, *LEGACY_THEMES):
            if key == resource.get_path(f'style/{name}/{name}.qss'):
                key = name
                break
    key = key.lower()
    return key if key in WORKSPACE_PALETTES else LEGACY_THEMES.get(key, DEFAULT_THEME)
