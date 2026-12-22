import os
import re
from typing import Optional

RE_DESKTOP_EXEC = re.compile(r'((?:^|\n)[ \t]*(TryExec|Exec)[ \t]*=)(.*)')


def find_appimage_file(folder: str) -> Optional[str]:
    for r, d, files in os.walk(folder):
        for f in files:
            if f.lower().endswith('.appimage'):
                return os.path.join(r, f)


def desktop_string(path) -> str:
    return str(path).replace('\\', '\\\\')


def desktop_exec(path) -> str:
    quoted = re.sub(r'([\\"$`])', lambda match: '\\' + match[0], str(path))
    return '"' + desktop_string(quoted.replace('%', '%%')) + '"'


def replace_desktop_entry_exec_command(desktop_entry: str, appname: str, file_path: str) -> str:
    executable = desktop_exec(file_path)
    treated_name = appname.strip().lower()

    def replace_command(match):
        prefix, key, value = match.groups()
        if key == 'TryExec':
            return ''
        words = value.split()
        if not words:
            return prefix
        for index, word in enumerate(words):
            if word.lower() == treated_name:
                words[index] = executable
                return prefix + ' '.join(words)
        return prefix + executable

    return RE_DESKTOP_EXEC.sub(replace_command, desktop_entry)
