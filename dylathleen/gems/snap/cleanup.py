"""Conservative dependency snapshots for optional cleanup after Snap removal."""
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re

import yaml

from dylathleen.api.abstract.model import DependencyLink

NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*(?:_[a-z0-9]+)?\Z')
REVISION = re.compile(r'(?:[1-9][0-9]*|x[1-9][0-9]*)\Z')
SYSTEM_TYPES = {'base', 'os', 'snapd', 'kernel', 'gadget'}
SCOPES = {'active', 'installed'}


class IncompleteInventory(Exception):
    pass


class CleanupChanged(Exception):
    pass


def _identifier(pattern, value):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise IncompleteInventory()
    return value


def _mapping(value):
    if not isinstance(value, dict):
        raise IncompleteInventory()
    return value


def _inventory(rows):
    if not isinstance(rows, list):
        raise IncompleteInventory()
    result = {}
    for value in rows:
        row = _mapping(value)
        name = _identifier(NAME, row.get('name'))
        rev = _identifier(REVISION, str(row.get('revision')))
        pkg_type, status = row.get('type'), row.get('status')
        if pkg_type not in SYSTEM_TYPES | {'app'} or status not in SCOPES or row.get('trymode'):
            raise IncompleteInventory()
        if (name, rev) in result:
            raise IncompleteInventory()
        result[name, rev] = (pkg_type, status, row.get('id'), row.get('base'))
    return result


def _interfaces(doc, key):
    for name, value in _mapping(doc.get(key) or {}).items():
        if not isinstance(name, str) or not name:
            raise IncompleteInventory()
        if isinstance(value, str):
            value = {'interface': value}
        attributes = _mapping(value if value is not None else {})
        if attributes.get('interface', name) == 'content':
            content = attributes.get('content', name)
            if not isinstance(content, str) or not content:
                raise IncompleteInventory()
            provider = attributes.get('default-provider')
            if provider is not None:
                if not isinstance(provider, str):
                    raise IncompleteInventory()
                provider = _identifier(NAME, provider.partition(':')[0])
            yield content, provider


def _metadata(directory, name, revision, pkg_type):
    path = directory / name / revision / 'meta' / 'snap.yaml'
    with path.open(encoding='utf-8') as stream:
        text = stream.read(1024 * 1024 + 1)
    if len(text) > 1024 * 1024:
        raise IncompleteInventory()
    doc = _mapping(yaml.safe_load(text))
    if doc.get('name') != name.partition('_')[0] or doc.get('type', 'app') != pkg_type:
        raise IncompleteInventory()
    return doc


def _connections(client):
    entries = _mapping(client.cleanup_connections()).get('established', [])
    if not isinstance(entries, list):
        raise IncompleteInventory()
    result = set()
    for value in entries:
        link = _mapping(value)
        consumer = _identifier(NAME, _mapping(link.get('plug')).get('snap'))
        provider = _identifier(NAME, _mapping(link.get('slot')).get('snap'))
        interface = link.get('interface')
        if not isinstance(interface, str) or not interface:
            raise IncompleteInventory()
        result.add((consumer, provider, interface))
    return result


@dataclass
class DependencySnapshot:
    identities: dict
    dependencies: dict
    evidence: dict
    components: set
    links: dict = field(default_factory=dict)

    def display_links(self):
        incoming = defaultdict(dict)
        for owner, edges in self.links.items():
            for provider, kinds in edges.items():
                incoming[provider][owner] = kinds

        def display(edges):
            return tuple(DependencyLink(name, name, 'system', tuple(sorted(kinds)))
                         for name, kinds in sorted(edges.items()))

        return {name: (display(self.links.get(name, {})), display(incoming[name])) for name in self.identities}

    def related_components(self, application):
        seen = {application}
        queue = [application]
        for name in queue:
            for provider in self.evidence.get(name, set()) - seen:
                seen.add(provider)
                queue.append(provider)
        return self.components.intersection(seen) - {application}

    def plan(self, selected):
        remaining = set(self.identities)
        selected = self.components.intersection(selected)
        result = []
        while selected:
            in_use = {provider for owner in remaining for provider in self.dependencies[owner] if provider != owner}
            removable = selected - in_use
            if not removable:
                break
            result.extend(sorted(removable))
            remaining.difference_update(removable)
            selected.difference_update(removable)
        return tuple(result)


def read_snapshot(client):
    """Use all installed revisions and reject any read across a changing inventory."""
    try:
        if client.cleanup_changes() != []:
            raise IncompleteInventory()
        directory = Path(client.mount_directory())
        if not directory.is_absolute():
            raise IncompleteInventory()
        inventory = _inventory(client.cleanup_inventory())
        identities, dependencies, evidence = defaultdict(list), defaultdict(set), defaultdict(set)
        providers, needs_content = defaultdict(set), defaultdict(set)
        links = defaultdict(lambda: defaultdict(set))
        declared = []
        components, protected = set(), set()
        for (name, revision), (pkg_type, status, snap_id, api_base) in sorted(inventory.items()):
            doc = _metadata(directory, name, revision, pkg_type)
            identities[name].append((revision, status, snap_id, pkg_type))
            dependencies[name]
            evidence[name]
            slots = tuple(_interfaces(doc, 'slots'))
            for content, _ in slots:
                providers[content].add(name)
            if (pkg_type == 'app' and slots and len(slots) == len(doc['slots'])
                    and not (doc.get('apps') or doc.get('hooks')
                             or (directory / name / revision / 'meta' / 'hooks').exists())):
                components.add(name)
            else:
                protected.add(name)
            base = doc.get('base', api_base or ('core' if pkg_type == 'app' else 'none'))
            if api_base and api_base != base:
                raise IncompleteInventory()
            if base != 'none':
                base = _identifier(NAME, base)
                dependencies[name].add(base)
                links[name][base].add('base')
            for content, provider in _interfaces(doc, 'plugs'):
                needs_content[name].add(content)
                if provider:
                    dependencies[name].add(provider)
                    links[name][provider].add('default_provider')
                    declared.append((name, content, provider))
            # A different Snap type or SDK component can have additional implicit requirements.
            for field in ('gadget', 'kernel'):
                if doc.get(field):
                    dependencies[name].add(_identifier(NAME, doc[field]))

        for owner, content, provider in declared:
            if provider in providers[content]:
                evidence[owner].add(provider)
        connections = _connections(client)
        for consumer, provider, interface in connections:
            if consumer not in identities:
                raise IncompleteInventory()
            if interface == 'content':
                evidence[consumer].add(provider)
                if consumer != provider:
                    links[consumer][provider].add('content')
            dependencies[consumer].add(provider)

        instances = defaultdict(set)
        for name in identities:
            instances[name.partition('_')[0]].add(name)
        for name in identities:
            dependencies[name].update(evidence[name])
            for provider in tuple(dependencies[name]):
                dependencies[name].update(instances[provider])
            for content in needs_content[name]:
                # Protect matching providers even when a plug is disconnected, ambiguous or omitted
                # from the active connections because its owner is on an older revision.
                dependencies[name].update(providers[content])
                for provider in providers[content] - {name}:
                    if not links[name][provider].intersection({'content', 'default_provider'}):
                        links[name][provider].add('possible_content')
        if (_inventory(client.cleanup_inventory()) != inventory or _connections(client) != connections
                or client.cleanup_changes() != []):
            raise IncompleteInventory()
        return DependencySnapshot(dict(identities), dict(dependencies), dict(evidence), components - protected, dict(links))
    except (OSError, ValueError, TypeError, yaml.YAMLError) as error:
        raise IncompleteInventory() from error
