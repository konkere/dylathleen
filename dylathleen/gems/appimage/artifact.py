import shutil
import subprocess
from time import monotonic
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from dylathleen.commons.view_utils import format_download_progress
from dylathleen.gems.appimage.transport import SourceError, bounded_body, request


def check_header(header):
    if (len(header) != 64 or header[:7] != b'\x7fELF\x02\x01\x01' or header[8:11] not in (b'AI\x01', b'AI\x02')
            or int.from_bytes(header[16:18], 'little') not in (2, 3)
            or header[18:24] != b'\x3e\x00\x01\x00\x00\x00'
            or int.from_bytes(header[52:54], 'little') != 64):
        raise SourceError('The file is not an x86-64 AppImage')


def probe_x86_64(artifact):
    with request(artifact.url, headers={'Range': 'bytes=0-63', 'Accept-Encoding': 'identity'}) as response:
        if response.status_code not in (200, 206):
            raise SourceError(f'AppImage header request returned HTTP {response.status_code}')
        check_header(next(response.iter_content(64), b''))


def verify(path, artifact=None, keyring=None):
    if not path.is_file() or path.is_symlink():
        raise SourceError('Invalid AppImage file')
    size = path.stat().st_size
    if artifact and artifact.size is not None and size != artifact.size:
        raise SourceError('AppImage size does not match the release metadata')
    digest = sha256()
    with path.open('rb') as stream:
        header = stream.read(64)
        check_header(header)
        digest.update(header)
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    actual = digest.hexdigest()
    if artifact and artifact.sha256 is not None and artifact.sha256.lower() != actual:
        raise SourceError('AppImage SHA-256 does not match the release metadata')
    if keyring:
        if not artifact or not artifact.signature_url:
            raise SourceError('No detached OpenPGP signature for this artifact')
        verify_signature(path, artifact.signature_url, keyring)
    return actual


def verify_signature(path, signature_url, keyring):
    executable = shutil.which('gpgv')
    keyring = Path(keyring).expanduser().resolve()
    if not executable or not keyring.is_file():
        raise SourceError('gpgv and a readable trusted keyring are required')
    with TemporaryDirectory(dir=path.parent) as directory:
        signature = Path(directory) / 'signature'
        with request(signature_url) as response:
            if response.status_code != 200:
                raise SourceError('Could not retrieve the OpenPGP signature')
            signature.write_bytes(bounded_body(response, 256 * 1024))
        try:
            subprocess.run([executable, '--homedir', directory, '--keyring', str(keyring), '--', str(signature), str(path)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=15)
        except (subprocess.SubprocessError, OSError) as error:
            raise SourceError('AppImage OpenPGP signature verification failed') from error


def download(path, artifact, watcher, label):
    headers = {'Accept-Encoding': 'identity'}
    if artifact.etag:
        headers['If-Match'] = artifact.etag
    elif artifact.last_modified:
        headers['If-Unmodified-Since'] = artifact.last_modified
    watcher.print(format_download_progress(label, 0, artifact.size))
    last_report = monotonic()
    reported_size = 0
    with request(artifact.url, headers=headers, timeout=(7, 30)) as response:
        if response.status_code != 200:
            raise SourceError(f'AppImage download returned HTTP {response.status_code}')
        for key, expected in (('ETag', artifact.etag), ('Last-Modified', None if artifact.etag else artifact.last_modified)):
            if expected is not None and response.headers.get(key) != expected:
                raise SourceError('Download changed since the last source check')
        maximum = artifact.size if artifact.size is not None else 4 * 1024**3
        total = artifact.size
        length = response.headers.get('Content-Length', '')
        if total is None and length.isascii() and length.isdecimal() and len(length) <= 10:
            if response.headers.get('Content-Encoding', 'identity').lower() == 'identity':
                total = int(length) or None
        with path.open('wb') as stream:
            size = 0
            for chunk in response.iter_content(1024 * 1024):
                if watcher.should_stop():
                    raise SourceError('AppImage download cancelled')
                size += len(chunk)
                if size > maximum:
                    raise SourceError('AppImage download exceeded the expected size')
                stream.write(chunk)
                if artifact.size:
                    watcher.change_progress(int(size * 100 / artifact.size))
                now = monotonic()
                if size > reported_size and now - last_report >= 1:
                    watcher.print(format_download_progress(label, size, total))
                    last_report, reported_size = now, size
        if watcher.should_stop():
            raise SourceError('AppImage download cancelled')
        if size > reported_size:
            watcher.print(format_download_progress(label, size, total))
