import shutil
import subprocess
from time import monotonic
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from dylathleen.api.progress import Phase, Progress
from dylathleen.commons.transfer import TransferProgress, response_size
from dylathleen.gems.appimage.transport import SourceError, bounded_body, request


class Cancelled(SourceError):
    pass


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


def verify(path, artifact=None, keyring=None, watcher=None, label=''):
    if not path.is_file() or path.is_symlink():
        raise SourceError('Invalid AppImage file')
    size = path.stat().st_size
    if artifact and artifact.size is not None and size != artifact.size:
        raise SourceError('AppImage size does not match the release metadata')
    digest = sha256()
    progress = TransferProgress(watcher, size, label, Phase.VERIFYING) if watcher is not None else None
    with path.open('rb') as stream:
        header = stream.read(64)
        check_header(header)
        digest.update(header)
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            if progress is not None:
                if watcher.should_stop():
                    raise Cancelled('AppImage verification cancelled')
                progress.update(stream.tell())
            digest.update(chunk)
    if progress is not None:
        progress.update(size, final=True)
    actual = digest.hexdigest()
    if artifact and artifact.sha256 is not None and artifact.sha256.lower() != actual:
        raise SourceError('AppImage SHA-256 does not match the release metadata')
    if keyring:
        if not artifact or not artifact.signature_url:
            raise SourceError('No detached OpenPGP signature for this artifact')
        if watcher is not None:
            watcher.report_progress(Progress(Phase.VERIFYING, label))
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
    watcher.report_progress(Progress(Phase.DOWNLOADING, label))
    with request(artifact.url, headers=headers, timeout=(7, 30)) as response:
        if response.status_code != 200:
            raise SourceError(f'AppImage download returned HTTP {response.status_code}')
        for key, expected in (('ETag', artifact.etag), ('Last-Modified', None if artifact.etag else artifact.last_modified)):
            if expected is not None and response.headers.get(key) != expected:
                raise SourceError('Download changed since the last source check')
        length = response_size(response.headers)
        if length is not None and artifact.size is not None and length != artifact.size:
            raise SourceError('AppImage download size does not match the release metadata')
        total = artifact.size if artifact.size is not None else length
        maximum = artifact.size if artifact.size is not None else 4 * 1024**3
        if total is not None and total > maximum:
            raise SourceError('AppImage download exceeded the expected size')
        progress = TransferProgress(watcher, total, label, clock=monotonic)
        with path.open('wb') as stream:
            size = 0
            for chunk in response.iter_content(1024 * 1024):
                if watcher.should_stop():
                    raise Cancelled('AppImage download cancelled')
                size += len(chunk)
                if size > maximum or (total is not None and size > total):
                    raise SourceError('AppImage download exceeded the expected size')
                stream.write(chunk)
                progress.update(size)
        if watcher.should_stop():
            raise Cancelled('AppImage download cancelled')
        if total is not None and size != total:
            raise SourceError('AppImage download ended before the expected size')
        progress.update(size, final=True)
