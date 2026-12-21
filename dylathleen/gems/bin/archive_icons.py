"""Optional, bounded resource capture during the existing member-selection pass."""
from pathlib import PurePosixPath

from dylathleen.commons.icons import MAX_LOCAL_BYTES, decode
from dylathleen.gems.bin.icons import DESKTOP_LIMIT, ReleaseIcon, icon_path, safe_path


class ArchiveIcons:
    def __init__(self):
        self.files = {}
        self.remaining = MAX_LOCAL_BYTES + DESKTOP_LIMIT

    def capture(self, name, size, open_member):
        if self.remaining <= 0 or not name.endswith(('.desktop', '.svg', '.png')) or not safe_path(name):
            return
        limit = DESKTOP_LIMIT if name.endswith('.desktop') else MAX_LOCAL_BYTES
        # Do not choose from an incomplete or ambiguous set of resources.
        if (not 0 < size <= min(limit, self.remaining) or name in self.files or len(self.files) >= 128):
            self.remaining = 0
            return
        try:
            with open_member() as stream:
                content = stream.read(size + 1)
            if len(content) != size:
                self.remaining = 0
                return
        except Exception:
            # Optional ZIP entries may be encrypted or use an unsupported codec.
            self.remaining = 0
            return
        self.files[name] = content
        self.remaining -= size

    def store(self, scope, key, entry):
        member = entry.get('package_path')
        if self.remaining <= 0 or not safe_path(member):
            return
        source = ReleaseIcon.for_entry(scope, key, entry)
        if source is None:
            return
        binary = PurePosixPath(member)
        # Match only the selected bundle, not other tools distributed in the archive.
        root = binary.parent
        if root.name == 'bin':
            root = root.parent
        paths = [name for name in self.files if PurePosixPath(name).is_relative_to(root)]
        icon = icon_path(paths, source.binary, lambda name, limit: self.files[name])
        if icon and decode(self.files[icon]) is not None:
            source.store(self.files[icon])
