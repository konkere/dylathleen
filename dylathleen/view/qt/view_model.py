from enum import Enum
from typing import NamedTuple

from dylathleen.api.abstract.model import SoftwarePackage, PackageStatus
from dylathleen.view.util.translation import I18n


class PackageViewStatus(Enum):
    LOADING = 0
    READY = 1


class PackageKey(NamedTuple):
    model_type: type[SoftwarePackage]
    identity: tuple


def package_view_key(model: SoftwarePackage) -> PackageKey | None:
    identity_provider = getattr(model, 'get_view_identity', None)
    if identity_provider is None:
        identity = (model.id,) if model.id else None
    else:
        identity = identity_provider()

    return PackageKey(type(model), identity) if identity is not None else None


def get_type_label(type_: str, gem: str, i18n: I18n) -> str:
    type_label = 'gem.{}.type.{}.label'.format(gem, type_.lower())
    return i18n.get(type_label, type_[:1].upper() + type_[1:]).strip()


class PackageView:

    def __init__(self, model: SoftwarePackage, i18n: I18n, excluded_updates: set[PackageKey] | None = None):
        self._excluded_updates = set() if excluded_updates is None else excluded_updates
        self.update_model(model)
        self.i18n = i18n

    def get_type_label(self) -> str:
        return get_type_label(self.model.get_type(), self.model.gem_name, self.i18n)

    def update_model(self, model: SoftwarePackage):
        self.model = model
        self.description_pending = getattr(model, 'description_pending', False) is True
        # Rows without a stable identity can only be tracked within this view.
        self.key = package_view_key(model) or PackageKey(type(model), (object(),))
        self.status = PackageViewStatus.LOADING if model.status == PackageStatus.LOADING_DATA else PackageViewStatus.READY

    @property
    def update_checked(self) -> bool:
        return (self.model.can_be_updated() and self.model.update and not self.model.is_update_ignored()
                and self.key not in self._excluded_updates)

    @update_checked.setter
    def update_checked(self, checked: bool):
        if checked:
            self._excluded_updates.discard(self.key)
        else:
            self._excluded_updates.add(self.key)

    @property
    def name(self) -> str:
        return self.model.name

    @property
    def application_name(self) -> str:
        """Use the same title for presentation and sorting, without the empty-cell placeholder."""
        return (getattr(self.model, 'application_title', None) or self.model.get_display_name() or '').strip()

    @property
    def display_name(self) -> str:
        return self.application_name or '...'

    def __repr__(self):
        return '{} ({})'.format(self.model.name, self.get_type_label())

    def __eq__(self, other):
        if isinstance(other, PackageView):
            return self.model == other.model
