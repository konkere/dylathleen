from datetime import datetime

from packaging.version import InvalidVersion, Version

from dylathleen.gems.appimage.catalogue import github_repository
from dylathleen.gems.appimage.sources import UpdateSource, asset_mask, github_tag, matching_assets


def legacy_source(pkg):
    """A legacy catalogue name or a similar application name is not source evidence."""
    if pkg.imported:
        return None
    repository = github_repository(pkg.repository)
    path = github_tag(pkg.url_download)
    if repository and path and repository == github_repository(pkg.url_download):
        return UpdateSource('github_releases', repository, asset_glob=asset_mask(path[1], path[0]))


def select_current(source, release, asset):
    return {
        'kind': source.kind,
        'location': source.location,
        'repository_id': source.repository_id,
        'tag': release.tag,
        'release_id': release.id,
        'artifact_id': asset.id,
        'url': asset.url,
        'published_at': release.published_at.isoformat() if release.published_at else None,
    }


def same_origin(current, source):
    return bool(current and source
                and current.get('kind') == source.kind and current.get('location') == source.location
                and current.get('repository_id') == source.repository_id)


def current_matches(current, release, asset):
    return (current.get('release_id') == release.id
            and current.get('artifact_id') == asset.id
            and bool(asset.id))


def old_version_is_newer(current, release):
    try:
        return Version(current['tag']) > Version(release.tag)
    except (KeyError, TypeError, InvalidVersion):
        return False


def newer_release(current, release):
    published = current.get('published_at')
    if published and release.published_at:
        try:
            return release.published_at > datetime.fromisoformat(published)
        except (TypeError, ValueError):
            pass
    try:
        return Version(release.tag) > Version(current['tag'])
    except (KeyError, TypeError, InvalidVersion):
        return False


def matching_releases(source, result):
    for release in result.releases:
        assets = matching_assets(release, source)
        if assets:
            yield release, assets


def same_legacy_artifact(url, asset):
    return (github_repository(url) == github_repository(asset.url)
            and github_tag(url) == github_tag(asset.url))
